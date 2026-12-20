// Laptop-style multi-touch trackpad.
//
//   1 finger   move (accelerated) | tap: left click | tap, then touch and move: drag
//   2 fingers  scroll in any direction with inertia | pinch: zoom | tap: right click
//   3 fingers  right/left: page back/forward | up: overview | down: home | tap: middle click
//   4 fingers  left/right: next/previous workspace | up: overview | down: home

const TRACKPAD = {
    frameMs: 16,
    tapMs: 300,             // longest touch that still counts as a tap
    tapDragMs: 180,         // how long a tap keeps the button down, waiting for a drag
    moveSlop: 4,            // px before a finger counts as moving
    scrollSlop: 6,
    pinchSlop: 14,
    swipeDistance: 40,
    minGain: 1.1,           // pointer acceleration: gain = minGain + gainPerSpeed * (px/ms)
    gainPerSpeed: 1.3,
    maxGain: 4,
    scrollPxPerStep: 22,    // finger travel per wheel notch
    zoomPerStep: 0.18,      // change of ln(finger distance) per zoom notch
    inertiaMinSpeed: 0.3,   // px/ms needed on release to keep scrolling
    inertiaStopSpeed: 0.05,
    inertiaDecayMs: 325,
};

const TAP_BUTTONS = { 1: 'left', 2: 'right', 3: 'middle' };

const SWIPE_GESTURES = {
    3: { right: 'back', left: 'forward', up: 'overview', down: 'home' },
    4: { right: 'workspace_prev', left: 'workspace_next', up: 'overview', down: 'home' },
};

function initTrackpad(el, send, vibrate) {
    const cfg = TRACKPAD;

    // ---- Output: movement is accumulated and sent at most once per frame ----
    const pending = { moveX: 0, moveY: 0, scrollX: 0, scrollY: 0, zoom: 0 };
    let frameTimer = null;

    function takeWhole(key) {
        const whole = Math.trunc(pending[key]);
        pending[key] -= whole;
        return whole;
    }

    function flush() {
        const dx = takeWhole('moveX'), dy = takeWhole('moveY');
        if (dx || dy) send({ type: 'mouse_move', dx, dy });
        const sx = takeWhole('scrollX'), sy = takeWhole('scrollY');
        if (sx || sy) send({ type: 'scroll', dx: sx, dy: sy });
        const steps = takeWhole('zoom');
        if (steps) send({ type: 'zoom', steps });
        return !!(dx || dy || sx || sy || steps);
    }

    function queue(changes) {
        for (const key in changes) pending[key] += changes[key];
        if (frameTimer === null) onFrame();
    }

    function onFrame() {
        frameTimer = flush() ? setTimeout(onFrame, cfg.frameMs) : null;
    }

    // ---- Left button: a tap holds it briefly so the next touch can turn into a drag ----
    let buttonDown = false;
    let releaseTimer = null;

    function pressButton() {
        flush();
        buttonDown = true;
        send({ type: 'mouse_down', button: 'left' });
    }

    function releaseButton() {
        clearTimeout(releaseTimer);
        releaseTimer = null;
        if (!buttonDown) return;
        flush();
        buttonDown = false;
        send({ type: 'mouse_up', button: 'left' });
    }

    function tap(fingers) {
        const button = TAP_BUTTONS[fingers];
        if (!button) return;
        vibrate();
        releaseButton();
        if (button === 'left') {
            pressButton();
            releaseTimer = setTimeout(releaseButton, cfg.tapDragMs);
        } else {
            flush();
            send({ type: 'mouse_click', button });
        }
    }

    // ---- Scrolling ----
    let inertiaTimer = null;

    // Natural scrolling: the content follows the fingers
    function scrollBy(axis, px) {
        queue({ [axis === 'x' ? 'scrollX' : 'scrollY']: -px / cfg.scrollPxPerStep });
    }

    function stopInertia() {
        const wasRunning = inertiaTimer !== null;
        clearInterval(inertiaTimer);
        inertiaTimer = null;
        return wasRunning;
    }

    function startInertia(axis, speed) {
        stopInertia();
        if (Math.abs(speed) < cfg.inertiaMinSpeed) return;
        let last = performance.now();
        inertiaTimer = setInterval(() => {
            const now = performance.now();
            const dt = now - last;
            last = now;
            scrollBy(axis, speed * dt);
            speed *= Math.exp(-dt / cfg.inertiaDecayMs);
            if (Math.abs(speed) < cfg.inertiaStopSpeed) stopInertia();
        }, cfg.frameMs);
    }

    // ---- Gesture recognition ----
    // `gesture` lives from the first finger down until the last finger up.
    // mode: null (undecided) | move | scroll | pinch | done (ignore until fingers change)
    let gesture = null;

    function measure(touches) {
        const points = Array.from(touches, t => ({ x: t.clientX, y: t.clientY }));
        const x = points.reduce((sum, p) => sum + p.x, 0) / points.length;
        const y = points.reduce((sum, p) => sum + p.y, 0) / points.length;
        const spread = points.length === 2
            ? Math.max(1, Math.hypot(points[0].x - points[1].x, points[0].y - points[1].y))
            : 0;
        return { x, y, spread };
    }

    // Fingers were added or removed: the centre jumps, so measure from here again
    function rebase(touches, time) {
        gesture.start = gesture.last = measure(touches);
        gesture.lastTime = time;
        gesture.speed = 0;
    }

    function onStart(e) {
        if (e.cancelable) e.preventDefault();
        const touches = e.targetTouches;
        const stoppedInertia = stopInertia();

        if (!gesture) {
            gesture = {
                startTime: e.timeStamp,
                fingers: 0,
                mode: null,
                canTap: !stoppedInertia,
                swiped: false,
            };
            // Touched again while the tap still holds the button: possible drag
            clearTimeout(releaseTimer);
            releaseTimer = null;
        }

        const dragging = buttonDown && gesture.mode === 'move';
        if (touches.length > 1 && !dragging) releaseButton();
        gesture.fingers = Math.max(gesture.fingers, touches.length);
        if (!dragging) gesture.mode = gesture.swiped ? 'done' : null;
        rebase(touches, e.timeStamp);
    }

    function onMove(e) {
        if (e.cancelable) e.preventDefault();
        if (!gesture || gesture.mode === 'done') return;

        const touches = e.targetTouches;
        const now = measure(touches);
        if (gesture.mode === null && !decideMode(touches.length, now)) return;

        const dt = Math.max(1, e.timeStamp - gesture.lastTime);
        const dx = now.x - gesture.last.x;
        const dy = now.y - gesture.last.y;

        if (gesture.mode === 'move') {
            const gain = Math.min(cfg.maxGain, cfg.minGain + cfg.gainPerSpeed * Math.hypot(dx, dy) / dt);
            queue({ moveX: dx * gain, moveY: dy * gain });
        } else if (gesture.mode === 'scroll') {
            const delta = gesture.axis === 'x' ? dx : dy;
            gesture.speed = gesture.speed * 0.6 + (delta / dt) * 0.4;
            scrollBy(gesture.axis, delta);
        } else if (gesture.mode === 'pinch') {
            queue({ zoom: Math.log(now.spread / gesture.last.spread) / cfg.zoomPerStep });
        }
        gesture.last = now;
        gesture.lastTime = e.timeStamp;
    }

    // Returns true once the movement is clear enough to act on
    function decideMode(fingers, now) {
        const dx = now.x - gesture.start.x;
        const dy = now.y - gesture.start.y;
        const travel = Math.hypot(dx, dy);
        const horizontal = Math.abs(dx) > Math.abs(dy);

        if (fingers === 1) {
            if (travel < cfg.moveSlop) return false;
            gesture.mode = 'move';
        } else if (fingers === 2) {
            const stretch = Math.abs(now.spread - gesture.start.spread);
            // With the thumb resting, a pinch still moves the centre by half the stretch
            const pinching = stretch > travel * 1.5;
            if (pinching ? stretch < cfg.pinchSlop : travel < cfg.scrollSlop) {
                if (stretch > cfg.scrollSlop) gesture.canTap = false;
                return false;
            }
            gesture.mode = pinching ? 'pinch' : 'scroll';
            gesture.axis = horizontal ? 'x' : 'y';
            pending.scrollX = pending.scrollY = pending.zoom = 0;
        } else {
            if (travel > cfg.scrollSlop * 2) gesture.canTap = false;
            if (travel < cfg.swipeDistance) return false;
            const direction = horizontal ? (dx > 0 ? 'right' : 'left') : (dy > 0 ? 'down' : 'up');
            const name = (SWIPE_GESTURES[fingers] || {})[direction];
            gesture.mode = 'done';
            gesture.swiped = true;
            gesture.canTap = false;
            if (name) {
                vibrate();
                send({ type: 'gesture', name });
            }
            return false;
        }
        gesture.canTap = false;
        return true;
    }

    function onEnd(e) {
        if (e.cancelable) e.preventDefault();
        if (!gesture) return;
        const touches = e.targetTouches;

        // A finger that rested before lifting means "stop here", not a flick
        if (gesture.mode === 'scroll' && e.timeStamp - gesture.lastTime < 50) {
            startInertia(gesture.axis, gesture.speed);
        }

        if (touches.length > 0) {
            // Fingers never lift at once: don't let the remaining ones nudge the pointer
            if (!(buttonDown && gesture.mode === 'move')) gesture.mode = 'done';
            rebase(touches, e.timeStamp);
            return;
        }

        const { fingers, canTap, startTime } = gesture;
        gesture = null;
        if (canTap && e.timeStamp - startTime < cfg.tapMs) {
            // Hide the phone keyboard, as tapping outside of the text field does
            if (document.activeElement) document.activeElement.blur();
            tap(fingers);
        } else {
            releaseButton();
        }
    }

    function cancel() {
        gesture = null;
        stopInertia();
        releaseButton();
    }

    el.addEventListener('touchstart', onStart, { passive: false });
    el.addEventListener('touchmove', onMove, { passive: false });
    el.addEventListener('touchend', onEnd, { passive: false });
    el.addEventListener('touchcancel', cancel);
    el.addEventListener('contextmenu', e => e.preventDefault());
    document.addEventListener('visibilitychange', () => { if (document.hidden) cancel(); });

    // Touches are handled above and never produce a click, so this is a real mouse
    el.addEventListener('click', () => {
        vibrate();
        send({ type: 'mouse_click', button: 'left' });
    });
}
