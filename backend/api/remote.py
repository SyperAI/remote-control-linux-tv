import os
import asyncio
import subprocess
import logging
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from .core import kill_app, active_processes

logger = logging.getLogger(__name__)
router = APIRouter()

ws_clients: set[WebSocket] = set()
_pactl_watcher_task: asyncio.Task | None = None
_last_combined_slaves: list[str] | None = None

class KeyModel(BaseModel):
    key: str

class TextModel(BaseModel):
    text: str

class AudioSinkModel(BaseModel):
    sink_name: str

class VolumeModel(BaseModel):
    action: str

class MouseModel(BaseModel):
    type: str = ""
    dx: float = 0
    dy: float = 0
    click: str = ""
    button: str = "left"
    steps: float = 0
    name: str = ""

class BluetoothMacModel(BaseModel):
    mac: str


def run_xdotool(args):
    """Helper to run xdotool with explicit DISPLAY and error logging"""
    env = os.environ.copy()
    env["DISPLAY"] = env.get("DISPLAY", ":0").strip("'\"")
        
    try:
        res = subprocess.run(["xdotool"] + args, env=env, capture_output=True, text=True)
        if res.returncode != 0:
            logger.error(f"xdotool error (code {res.returncode}): {res.stderr.strip()}")
        return res
    except Exception as e:
        logger.error(f"xdotool execution failed: {e}")
        raise e

MOUSE_BUTTONS = {"left": "1", "middle": "2", "right": "3"}
WHEEL_UP, WHEEL_DOWN, WHEEL_LEFT, WHEEL_RIGHT = "4", "5", "6", "7"
MAX_WHEEL_STEPS = 20

GESTURES = {
    "back": ["key", "alt+Left"],
    "forward": ["key", "alt+Right"],
    "overview": ["key", "super"],
    "workspace_next": ["set_desktop", "--relative", "--", "1"],
    "workspace_prev": ["set_desktop", "--relative", "--", "-1"],
}

def _wheel_args(steps: int, negative_button: str, positive_button: str) -> list[str]:
    """Wheel notches as chained press/release pairs (`xdotool click` sleeps 12ms per click)."""
    button = positive_button if steps > 0 else negative_button
    return ["mousedown", button, "mouseup", button] * min(abs(steps), MAX_WHEEL_STEPS)

def pointer_args(event: dict) -> list[str]:
    """Translate a trackpad event into xdotool arguments. Empty list means nothing to do."""
    event_type = event.get("type")
    if event_type == "mouse_move":
        dx, dy = int(event.get("dx", 0)), int(event.get("dy", 0))
        return ["mousemove_relative", "--", str(dx), str(dy)] if dx or dy else []
    if event_type in ("mouse_click", "mouse_down", "mouse_up"):
        command = {"mouse_click": "click", "mouse_down": "mousedown", "mouse_up": "mouseup"}[event_type]
        return [command, MOUSE_BUTTONS.get(event.get("button", "left"), "1")]
    if event_type == "scroll":
        return (
            _wheel_args(int(event.get("dy", 0)), WHEEL_UP, WHEEL_DOWN)
            + _wheel_args(int(event.get("dx", 0)), WHEEL_LEFT, WHEEL_RIGHT)
        )
    if event_type == "zoom":
        wheel = _wheel_args(int(event.get("steps", 0)), WHEEL_DOWN, WHEEL_UP)
        return ["keydown", "ctrl", *wheel, "keyup", "ctrl"] if wheel else []
    if event_type == "gesture":
        return GESTURES.get(event.get("name"), [])
    return []

def minimize_active_window():
    env = os.environ.copy()
    env["DISPLAY"] = env.get("DISPLAY", ":0").strip("'\"")
    cmd = "xdotool windowminimize $(xdotool getactivewindow) || xdotool key alt+Tab"
    subprocess.run(cmd, env=env, shell=True)

def handle_pointer_event(event: dict):
    if event.get("type") == "gesture" and event.get("name") == "home":
        minimize_active_window()
        return
    args = pointer_args(event)
    if args:
        run_xdotool(args)

def _pactl_env():
    """Build environment variables for PulseAudio/PipeWire pactl."""
    env = os.environ.copy()
    # Strip any accidental quotes from naive bash exports
    env["XDG_RUNTIME_DIR"] = env.get("XDG_RUNTIME_DIR", "/run/user/1000").strip("'\"")
    env["PULSE_SERVER"] = env.get("PULSE_SERVER", f"unix:{env['XDG_RUNTIME_DIR']}/pulse/native").strip("'\"")
    return env

def run_pactl(args):
    """Helper to run pactl with proper PulseAudio systemd env variables"""
    return subprocess.run(["pactl"] + args, env=_pactl_env(), capture_output=True, text=True)

def get_default_sink():
    try:
        res = run_pactl(["get-default-sink"])
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
        res_info = run_pactl(["info"])
        for line in res_info.stdout.splitlines():
            if line.startswith("Default Sink:"):
                return line.replace("Default Sink:", "").strip()
    except Exception as e:
        logger.error(f"Error getting default sink: {e}")
    return ""

def unload_combine_sink():
    """Unload all instances of module-combine-sink by their module ID or name"""
    try:
        res = run_pactl(["list", "modules", "short"])
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                parts = line.strip().split()
                if len(parts) >= 2 and parts[1] == "module-combine-sink":
                    run_pactl(["unload-module", parts[0]])
        run_pactl(["unload-module", "module-combine-sink"])
    except Exception as e:
        logger.error(f"Error unloading module-combine-sink: {e}")

def get_bluetooth_sinks():
    """Returns a list of sink names for connected Bluetooth audio devices."""
    res = run_pactl(["list", "sinks"])
    if res.returncode != 0:
        return []
    
    sinks = []
    current_sink = {"name": "", "is_bluetooth": False, "description": ""}
    for line in res.stdout.splitlines():
        line = line.strip()
        if line.startswith("Sink #"):
            if current_sink.get("name"):
                sinks.append(current_sink)
            current_sink = {"name": "", "is_bluetooth": False, "description": ""}
        elif line.startswith("Name:"):
            name = line.replace("Name:", "").strip()
            current_sink["name"] = name
            if "bluez" in name.lower():
                current_sink["is_bluetooth"] = True
        elif line.startswith("Description:"):
            current_sink["description"] = line.replace("Description:", "").strip()
        elif any(k in line for k in ['device.bus = "bluetooth"', 'device.api = "bluez5"', 'api.bluez5', 'bluetooth']):
            current_sink["is_bluetooth"] = True
            
    if current_sink.get("name"):
        sinks.append(current_sink)
        
    bt_sinks = [
        s["name"] for s in sinks 
        if s["is_bluetooth"] and s["name"] != "combined_audio"
    ]
    return bt_sinks

def move_all_sink_inputs_to(target_sink):
    """Move currently playing audio streams to the target sink so audio switches immediately"""
    try:
        res = run_pactl(["list", "sink-inputs", "short"])
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                parts = line.strip().split()
                if parts:
                    input_id = parts[0]
                    run_pactl(["move-sink-input", input_id, target_sink])
    except Exception as e:
        logger.error(f"Error moving sink inputs: {e}")

def set_card_profile_a2dp(mac: str):
    """Enforce A2DP (stereo sink) profile for Bluetooth device to avoid single-SCO channel hardware drops"""
    card_name = f"bluez_card.{mac.replace(':', '_')}"
    for prof in ["a2dp_sink", "a2dp-sink", "a2dp_sink_sbc", "a2dp_sink_aac"]:
        if run_pactl(["set-card-profile", card_name, prof]).returncode == 0:
            logger.info(f"Successfully set {card_name} profile to {prof}")
            break

def _has_sink(sink_name: str) -> bool:
    res = run_pactl(["list", "sinks", "short"])
    return res.returncode == 0 and any(len(p := line.split()) >= 2 and p[1] == sink_name for line in res.stdout.splitlines())

def _has_pulse_combine_module() -> bool:
    res = run_pactl(["list", "modules", "short"])
    return res.returncode == 0 and any(len(p := line.split()) >= 2 and p[1] == "module-combine-sink" for line in res.stdout.splitlines())

def _load_combine_sink(bt_sinks: list[str]):
    slaves_arg = f"slaves={','.join(bt_sinks)}"
    logger.info(f"Loading module-combine-sink with {slaves_arg}")
    res = run_pactl([
        "load-module", "module-combine-sink",
        "sink_name=combined_audio",
        slaves_arg,
        "sink_properties=device.description=Combined_Bluetooth_Headphones"
    ])
    if res.returncode == 0:
        run_pactl(["set-default-sink", "combined_audio"])
        move_all_sink_inputs_to("combined_audio")
    return res

def sync_combine_sink_if_active() -> bool:
    """If combined_audio is active, re-sync slaves when Bluetooth sinks change."""
    global _last_combined_slaves
    if get_default_sink() != "combined_audio":
        return False
    if not _has_pulse_combine_module():
        return False
    bt_sinks = sorted(get_bluetooth_sinks())
    if bt_sinks == _last_combined_slaves:
        return False
    unload_combine_sink()
    if bt_sinks:
        _load_combine_sink(bt_sinks)
        _last_combined_slaves = bt_sinks
    else:
        _last_combined_slaves = None
    return True

@router.post("/kill_active")
async def kill_active():
    killed_any = False
    for app_id in list(active_processes.keys()):
        await kill_app(app_id)
        killed_any = True
    if killed_any:
        return {"status": "success", "message": "All active applications closed"}
    return {"status": "success", "message": "No active applications"}

@router.post("/home")
async def go_home():
    try:
        minimize_active_window()
        return {"status": "success", "message": "Going home"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@router.post("/input")
async def remote_input(key_data: KeyModel):
    try:
        run_xdotool(["key", key_data.key])
        return {"status": "success"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@router.post("/type")
async def remote_type(data: TextModel):
    try:
        run_xdotool(["type", "--delay", "5", data.text])
        return {"status": "success"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@router.post("/mouse")
async def remote_mouse(mouse_data: MouseModel):
    try:
        event = mouse_data.model_dump()
        if not event["type"]:
            event["type"] = "mouse_click" if mouse_data.click else "mouse_move"
        handle_pointer_event(event)
        return {"status": "success"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@router.post("/volume")
async def control_volume(vol_data: VolumeModel):
    try:
        if vol_data.action == "up":
            run_pactl(["set-sink-volume", "@DEFAULT_SINK@", "+5%"])
        elif vol_data.action == "down":
            run_pactl(["set-sink-volume", "@DEFAULT_SINK@", "-5%"])
        elif vol_data.action == "mute":
            run_pactl(["set-sink-mute", "@DEFAULT_SINK@", "toggle"])
        else:
            return {"status": "error", "message": "Unknown action"}
            
        return {"status": "success"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

def build_audio_outputs_payload():
    try:
        result = run_pactl(["list", "sinks"])
        sinks = []
        
        sinks.append({"id": "special_combine_audio", "name": "🎧 Play on ALL Bluetooth Headphones"})
        
        current_name = None
        for line in result.stdout.split("\n"):
            line = line.strip()
            if line.startswith("Name:"):
                current_name = line.replace("Name:", "").strip()
            elif line.startswith("Description:") and current_name:
                desc = line.replace("Description:", "").strip()
                if current_name != "combined_audio":
                    sinks.append({"id": current_name, "name": desc})
                current_name = None
        
        default_sink = get_default_sink()
        active_id = "special_combine_audio" if default_sink == "combined_audio" else default_sink
        
        if len(sinks) > 1:
            return {"status": "success", "outputs": sinks, "current": active_id}
        return {"status": "success", "outputs": [{"id": "fallback", "name": "No devices found"}], "current": ""}
    except Exception as e:
        logger.error(f"Error listing audio sinks: {e}")
        return {"status": "success", "outputs": [{"id": "dummy1", "name": "TV AudioOut (HDMI)"}], "current": ""}

async def broadcast_audio_outputs():
    if not ws_clients:
        return
    payload = {"type": "audio_outputs", **await asyncio.to_thread(build_audio_outputs_payload)}
    for ws in list(ws_clients):
        try:
            await ws.send_json(payload)
        except Exception:
            ws_clients.discard(ws)

async def _delayed_audio_broadcast(delay: float = 1.5, bt_mac: str | None = None):
    await asyncio.sleep(delay)
    if bt_mac:
        await asyncio.to_thread(set_card_profile_a2dp, bt_mac)
    await asyncio.to_thread(sync_combine_sink_if_active)
    await broadcast_audio_outputs()

async def _watch_pactl_events():
    global _pactl_watcher_task
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            "pactl", "subscribe",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=_pactl_env()
        )
        while proc.stdout:
            line_bytes = await proc.stdout.readline()
            if not line_bytes:
                break
            line = line_bytes.decode(errors="ignore")
            if any(tok in line for tok in (" on sink ", " on card ", "change' on server")):
                while True:
                    try:
                        extra = await asyncio.wait_for(proc.stdout.readline(), timeout=0.4)
                        if not extra:
                            break
                    except asyncio.TimeoutError:
                        break
                await asyncio.to_thread(sync_combine_sink_if_active)
                await broadcast_audio_outputs()
    except (FileNotFoundError, OSError, asyncio.CancelledError):
        pass
    except Exception as e:
        logger.debug(f"pactl watcher stopped: {e}")
    finally:
        if proc and proc.returncode is None:
            proc.terminate()
        _pactl_watcher_task = None

def _ensure_pactl_watcher():
    global _pactl_watcher_task
    if _pactl_watcher_task is None or _pactl_watcher_task.done():
        _pactl_watcher_task = asyncio.create_task(_watch_pactl_events())

@router.websocket("/ws")
async def remote_ws(websocket: WebSocket):
    await websocket.accept()
    ws_clients.add(websocket)
    _ensure_pactl_watcher()
    held_buttons: set[str] = set()
    try:
        initial = await asyncio.to_thread(build_audio_outputs_payload)
        await websocket.send_json({"type": "audio_outputs", **initial})
        while True:
            data = await websocket.receive_json()
            if data.get("type") == "mouse_down":
                held_buttons.add(data.get("button", "left"))
            elif data.get("type") == "mouse_up":
                held_buttons.discard(data.get("button", "left"))
            await asyncio.to_thread(handle_pointer_event, data)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.debug(f"WebSocket closed: {e}")
    finally:
        ws_clients.discard(websocket)
        # The phone may disconnect mid-drag: never leave a button stuck down
        for button in held_buttons:
            handle_pointer_event({"type": "mouse_up", "button": button})

@router.get("/audio_outputs")
async def get_audio_outputs():
    return build_audio_outputs_payload()

@router.post("/audio_outputs")
async def set_audio_output(sink_data: AudioSinkModel):
    global _last_combined_slaves
    try:
        unload_combine_sink()
        
        if sink_data.sink_name == "special_combine_audio":
            if _has_sink("combined_audio"):
                _last_combined_slaves = None
                run_pactl(["set-default-sink", "combined_audio"])
                move_all_sink_inputs_to("combined_audio")
                return {
                    "status": "success",
                    "message": "Звук выводится через нативный PipeWire combine-stream"
                }

            bt_sinks = sorted(get_bluetooth_sinks())
            if not bt_sinks:
                _last_combined_slaves = None
                return {
                    "status": "error",
                    "message": "Bluetooth-наушники не найдены. Подключите Bluetooth-устройства перед включением этого режима."
                }
            
            res = _load_combine_sink(bt_sinks)
            if res.returncode != 0:
                _last_combined_slaves = None
                logger.error(f"Failed to load module-combine-sink: {res.stderr}")
                return {
                    "status": "error",
                    "message": f"Не удалось объединить выходы: {res.stderr.strip()}"
                }
                
            _last_combined_slaves = bt_sinks
            return {
                "status": "success",
                "message": f"Звук выводится только на Bluetooth ({len(bt_sinks)} устр.)"
            }
        else:
            _last_combined_slaves = None
            run_pactl(["set-default-sink", sink_data.sink_name])
            move_all_sink_inputs_to(sink_data.sink_name)
            return {"status": "success", "message": "Audio output changed"}
    except Exception as e:
        logger.error(f"Error setting audio output: {e}")
        return {"status": "error", "message": str(e)}

@router.get("/bluetooth")
async def list_bluetooth():
    try:
        res = subprocess.run(["bluetoothctl", "devices"], capture_output=True, text=True)
        
        devices = []
        for line in res.stdout.split('\n'):
            if line.startswith("Device"):
                parts = line.split(" ", 2)
                if len(parts) == 3:
                    mac, name = parts[1], parts[2].strip()
                    info = subprocess.run(["bluetoothctl", "info", mac], capture_output=True, text=True)
                    connected = "Connected: yes" in info.stdout
                    devices.append({"mac": mac, "name": name, "connected": connected})
        
        return {"status": "success", "devices": devices}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@router.post("/bluetooth/connect")
async def bt_connect(data: BluetoothMacModel):
    try:
        # Trust device first to ensure BlueZ doesn't reject connection
        subprocess.run(["bluetoothctl", "trust", data.mac], capture_output=True, timeout=5)
        res = subprocess.run(["bluetoothctl", "connect", data.mac], capture_output=True, text=True, timeout=15)
        asyncio.create_task(_delayed_audio_broadcast(1.5, bt_mac=data.mac))
        return {"status": "success", "message": res.stdout.strip()}
    except Exception as e:
        logger.error(f"Error connecting Bluetooth {data.mac}: {e}")
        return {"status": "error", "message": str(e)}

@router.post("/bluetooth/disconnect")
async def bt_disconnect(data: BluetoothMacModel):
    try:
        subprocess.run(["bluetoothctl", "disconnect", data.mac], capture_output=True, text=True, timeout=10)
        asyncio.create_task(_delayed_audio_broadcast(1.5))
        return {"status": "success"}
    except Exception as e:
        logger.error(f"Error disconnecting Bluetooth {data.mac}: {e}")
        return {"status": "error", "message": str(e)}
