# Linux Smart TV Dashboard & Remote

A lightweight, modern web-based dashboard designed to turn any Linux desktop/HTPC into a Smart TV. It provides a beautiful, visually appealing interface to launch your favorite apps directly on the host machine, and includes a **Progressive Web App (PWA) Mobile Remote Control** to navigate, type, control volume, manage Bluetooth, and manage user profiles from your smartphone.

> **💡 Fun Fact:** This entire project and its rich feature set were designed, written, and debugged with the assistance of **Antigravity** (an agentic AI system by Google DeepMind).

## Features

- **Progressive Web App (PWA) Remote**: Install the remote directly to your smartphone's home screen (`/remote` with `manifest.json` and `/sw.js`) for a native app experience.
- **D-Pad & Trackpad Modes**: Navigate via D-Pad, or switch to Trackpad mode for low-latency virtual mouse control over WebSocket (`/api/remote/ws`) and live text typing (including Backspace on empty input), plus fullscreen toggle and Home/Close App controls.
- **Laptop-Style Trackpad Gestures**:
  - 1 finger: move with acceleration, tap to left-click, tap then swipe to drag.
  - 2 fingers: scroll vertically or horizontally with inertia, pinch to zoom (Ctrl + wheel), tap to right-click.
  - 3 fingers: swipe right/left for page back/forward, up for overview (Super key), down for home, tap to middle-click.
  - 4 fingers: swipe left/right for next/previous workspace, up for overview, down for home.
- **User Profiles & Parental Controls**: Create multiple user profiles, each with its own custom wallpaper (URL or uploaded image), app shortcuts, visibility toggles, and optional password protection.
- **Moonlight Game Streaming**: Launch Moonlight (via Flatpak) to stream games from your main PC directly to the TV.
- **YouTube TV, Custom Web Apps & Custom Apps**:
  - Launches isolated Kiosk-mode Chromium instances for YouTube TV and unlimited Custom Browser Links (Netflix, Twitch, etc.), with persistent per-profile sessions stored in `browser_sessions/<profile_id>/`.
  - Launch arbitrary Linux commands/applications (`Custom Apps`) directly from the TV dashboard with custom icons.
- **Advanced Audio & Bluetooth**: List, trust, connect, and disconnect Bluetooth devices from the remote (enforcing A2DP stereo profile on connect). Features real-time audio output sync over WebSocket (`pactl subscribe`) and a **Play on ALL Bluetooth Headphones** mode supporting both native PipeWire `combined_audio` and PulseAudio `module-combine-sink`.
- **Native Gamepad Support**: Navigate the main Smart TV dashboard using a physical Xbox, PlayStation, or generic controller via the browser Gamepad API (automatically pauses when an external app such as Moonlight is running).

## Architecture

1. **Frontend**: HTML / Tailwind CSS / Vanilla JS (`frontend/templates/`, `frontend/static/`). Provides the TV Dashboard (`/`), Mobile Remote (`/remote`), and PWA Service Worker (`/sw.js`).
2. **Backend**: Python / FastAPI (`backend/main.py`, `backend/api/core.py`, `backend/api/remote.py`). Provides REST endpoints (`/api`, `/api/remote`) and a WebSocket endpoint (`/api/remote/ws`) to launch/kill graphical processes, manage DBus/PulseAudio sessions, switch audio outputs, control Bluetooth devices, and emulate virtual keyboard/mouse inputs.

## Prerequisites

- **OS**: Linux (Configured for **X11** sessions; Wayland restricts virtual input tools like `xdotool`).
- **Python**: 3.13+ and `uv` (or `pip` with `requirements.txt`).
- **Browser**: `chromium` (for YouTube TV and custom web apps).
- **Streaming**: `flatpak` and `com.moonlight_stream.Moonlight` (optional, for Moonlight).
- **System Tools**:
  - `xdotool` (Required for D-Pad, Trackpad mouse/click, typing, and minimizing windows).
  - `pulseaudio` or `pipewire-pulse` (Requires `pactl` for volume control, audio routing, `pactl subscribe` live updates, and `module-combine-sink` / PipeWire `combined_audio`).
  - `bluetoothctl` (For managing Bluetooth devices).

## Installation & Setup

1. Clone the repository:
   ```bash
   git clone https://github.com/SyperAI/remote-control-linux-tv.git
   cd remote-control-linux-tv
   ```

2. Install backend dependencies using `uv`:
   ```bash
   uv sync
   ```
   *(Alternatively, install with `pip install -r requirements.txt`.)*

3. Start the application:
   ```bash
   uv run backend/main.py
   ```
   To run with HTTPS, pass `--ssl-certfile` and `--ssl-keyfile` (or set `SSL_CERTFILE` and `SSL_KEYFILE` environment variables); omitting them starts plain HTTP as before:
   ```bash
   uv run backend/main.py --ssl-certfile /path/to/cert.pem --ssl-keyfile /path/to/key.pem --port 8443
   ```
   *(Note: For reliable DBus and audio routing on autostart, running this via a `systemd` `--user` service is recommended.)*

4. **TV Screen:** Open your browser in fullscreen/kiosk mode pointing to `http://localhost:8000`.
5. **Mobile Remote:** Open your smartphone browser to `http://<YOUR_LINUX_IP>:8000/remote` and tap "Add to Home Screen" to install the PWA.

## Configuration & Storage

All configuration is managed through the **Settings & Profiles** tab (the Gear icon) in the mobile remote:
- Profile settings, `moonlight_host`, custom links, and custom apps are stored in `settings.json` in the project root.
- Uploaded wallpapers are saved to `frontend/static/`.
- Persistent Chromium sessions for YouTube TV and custom web links are stored per profile in `browser_sessions/<profile_id>/`.
