"""Rowlet pose controls in drawing space. All time values are seconds.

Movement is sampled on a continuous timeline. The same pose works at any
desktop refresh rate and can be reproduced by the preview and layer exporter.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from math import cos, exp, hypot, sin, tanh, tau


def clamp(x, low=0.0, high=1.0):
    return max(low, min(high, x))


def smooth(x):
    v = clamp(x)
    return v * v * (3.0 - 2.0 * v)


def window(t, start, end, attack=0.18, release=0.24):
    return smooth((t - start) / attack) * smooth((end - t) / release)


def blink_at(t):
    # Short close, hold, then reopen more slowly than the upper lid fell.
    cycle = t % 17.19
    return max(
        window(cycle, at, at + length, 0.066, length - 0.108)
        for at, length in ((2.40, 0.23), (5.94, 0.255), (6.31, 0.205), (10.61, 0.265), (15.2, 0.235))
    )


@dataclass(frozen=True, slots=True)
class Pose:
    # Camera-relative head and chest direction, translated through a round face.
    yaw: float = 0.49
    pitch: float = -0.04
    roll: float = -10.5
    torso: float = 0.45
    bank: float = 0.0
    # Expressions and secondary motion.
    closed: float = 0.0
    look_x: float = 0.0
    look_y: float = 0.0
    joy: float = 0.0
    affection: float = 0.0
    worry: float = 0.0
    sleep: float = 0.0
    recline: float = 0.0
    gape: float = 0.0
    bubble: float = 0.0
    breath: float = 0.0
    settle: float = 0.0
    # Independent shoulder lifts, feather fan angles, feet, and secondary motion.
    left: float = 0.0
    right: float = 0.0
    flap_l: float = 0.0
    flap_r: float = 0.0
    flex_l: float = 0.0
    flex_r: float = 0.0
    hop: float = 0.0
    feet: float = 0.0
    leaves: float = 0.0
    ruffle: float = 0.0
    glint: float = 0.0
    time: float = 0.0


def pose_at(
    t,
    gaze=(0.0, 0.0),
    joy=0.0,
    sleep=0.0,
    worry=0.0,
    flying=0.0,
    direction=0.0,
    *,
    tap_age=None,
    focus=0.0,
    stroking=0.0,
    recline=0.0,
    eyes=None,
    chest_x=None,
    curiosity=0.0,
    landing=0.0,
    wing_time=None,
):
    """Resolve gesture priority, then derive pose for the screen or an export."""
    x, y = (clamp(v, -1.0, 1.0) for v in gaze)
    ex, ey = (x, y) if eyes is None else eyes
    chest = x if chest_x is None else chest_x
    focus = clamp(focus)
    flying, joy = clamp(flying), clamp(joy)
    direction = clamp(direction, -1.0, 1.0)
    # Grabbing wakes the bird. Attention concerns don't mix with a happy reaction.
    pet = clamp(stroking) * (1.0 - flying)
    joy *= (1.0 - flying) * (1.0 - pet)
    sleep = clamp(sleep) * (1.0 - max(joy, pet, flying))
    rest = clamp(recline) * sleep
    worry = clamp(worry) * (1.0 - max(joy, pet, flying, sleep))
    quiet = 1.0 - max(joy, worry, sleep, pet, flying)
    curiosity *= quiet
    # The eye follows first, then the head, then the chest.
    x *= 1.0 - sleep
    y *= 1.0 - sleep
    breath = sin(tau * t / 3.56) * (1.0 - sleep) + sin(tau * t / 4.15) * sleep
    nod = smooth((cos(1.25 * t) - 0.55) / 0.45) * sleep * (1.0 - rest)
    beat = tau * t / 3.56
    # Waving once in greeting, as opposed to a constant flapping loop.
    age = (t % 1.92) if tap_age is None else tap_age
    startle = window(age, 0.0, 0.28, 0.11, 0.16) * joy
    reach = window(age, 0.085, 1.68, 0.405, 0.425) * joy
    # A short parabolic hop. Feet launch after the anticipation and meet
    # the floor just before the chest recoils on landing.
    jump = clamp((age - 0.18) / 0.65)
    bounce = 4 * jump * (1.0 - jump) * joy
    land = window(age, 0.78, 1.12, 0.10, 0.23) * joy + landing
    chirp = joy * (window(age, 0.32, 0.78, 0.13, 0.18) + 0.62 * window(age, 0.85, 1.19, 0.09, 0.15))
    smile = window(age, 0.185, 1.56, 0.136, 0.224) * joy
    # Lock strokes to launch, not the app's uptime. The wing tips flex
    # behind the wrist and the chest rises after the downstroke.
    u = t if wing_time is None else wing_time
    flap = tau * (2.43 * u + 0.018 * sin(2.7 * u)) + 0.45
    paw = sin(age * 11.8 - 0.8)
    wing_l = reach + flying * (0.929 + 0.045 * sin(flap))
    wing_r = 0.115 * bounce + flying * (0.929 + 0.045 * sin(flap + 0.19))
    tilt = -9.4 + 3.7 * sin(t * 0.74) + 2.4 * sin(t * 1.21 - 1.2)
    roll = (tilt * (1.0 - focus) + (8 * x - 1.5) * focus) * quiet
    roll += (
        (8.0 + 3.0 * sin(t * 1.22)) * sleep
        + 13 * worry
        + 9 * reach
        + 7 * direction * flying
        - (12 + 2.5 * sin(t * 5.6)) * pet
        + 12 * curiosity
    )
    # Slowly swivel when someone moves near the character. No axial drift on sleep.
    yaw = (0.48 + 0.07 * sin(t * 0.68)) * (1.0 - focus) + 0.89 * x * focus
    yaw = (
        yaw * (1.0 - max(sleep, joy, pet, flying, worry))
        + 0.39 * sleep
        - 0.14 * reach
        + 0.36 * direction * flying
        + 0.18 * pet
        + 0.08 * worry
    )
    yawn = sleep * window(t % 19.0, 12.85, 14.23, 0.63, 0.43) * (1.0 - rest)
    snore = 0.84 + 0.13 * sin(tau * t / 4.15 - 0.31)
    torso = (0.42 + 0.05 * sin(0.58 * t)) * (1.0 - focus) + 0.45 * chest * focus
    torso = (
        torso * (1.0 - max(sleep, joy, worry, flying, pet))
        + 0.22 * sleep
        - 0.14 * reach
        + 0.01 * worry
        + 0.08 * pet
        + 0.17 * direction * flying
    )
    if rest:
        yaw -= 0.04 * rest
        roll -= (16.0 + 2.7 * sin(1.22 * t)) * rest
        wing_l += 0.93 * rest
        wing_r += 0.85 * rest
    return Pose(
        yaw=yaw,
        pitch=y * 0.92 * focus * quiet
        + 0.42 * sleep
        + 0.19 * nod
        - 0.22 * reach
        + 0.15 * worry
        + 0.19 * pet
        - 0.76 * yawn
        - 1.35 * rest,
        roll=roll,
        torso=torso,
        bank=4.9 * direction * flying + 1.7 * reach - 3.4 * rest,
        closed=max(blink_at(t), smooth(sleep), smile, smooth(pet)),
        look_x=ex * quiet,
        look_y=ey * quiet,
        joy=joy,
        sleep=sleep,
        worry=worry,
        recline=rest,
        affection=pet,
        gape=clamp(chirp + yawn + 0.30 * worry + snore * rest),
        bubble=(0.79 + 0.21 * sin(tau * t / 4.15 - 0.34)) * sleep * (1.0 - yawn),
        breath=breath,
        settle=clamp(
            0.092 * sleep
            + 0.026 * nod
            + 0.051 * land
            + 0.056 * startle
            + (0.046 + 0.015 * sin(8.0 * t)) * pet
            - 0.077 * rest
            - 0.049 * yawn,
            0,
            0.18,
        ),
        left=clamp(wing_l),
        right=clamp(wing_r),
        flap_l=reach * (48.0 + 17.0 * paw)
        + flying * (9.0 + 33.0 * sin(flap - 0.45))
        - (34.0 + 1.2 * breath) * rest,
        flap_r=9.0 * bounce + flying * (9.0 + 33.0 * sin(flap - 0.26)) - (8.0 - 1.5 * breath) * rest,
        flex_l=flying * cos(flap - 0.45) + 0.53 * reach * cos(age * 11.8 - 0.8),
        flex_r=flying * cos(flap - 0.26),
        hop=89.0 * bounce + (64.0 + 18.0 * sin(flap - 1.9)) * flying,
        feet=clamp(0.92 * bounce + flying),
        leaves=1.9 * sin(beat - 0.78) + 4.7 * reach * paw + flying * 4.0 * sin(flap - 1.08),
        ruffle=0.53 * sin(beat - 0.44) + 0.47 * sin(beat * 1.49) + pet * sin(11 * t),
        glint=reach,
        time=t,
    )


# The animation gallery, gestures and desktop share the same time axis.
ACTIONS = {
    "tilt": ("歪头", 2.65),
    "wave": ("招手", 2.04),
    "fly": ("扑翅", 3.15),
    "report": ("报信", 2.46),
    "hop": ("蹦跳", 2.45),
    "stretch": ("伸懒腰", 3.48),
    "snuggle": ("撒娇", 2.95),
    "doze": ("打盹", 4.60),
    "dream": ("熟睡", 7.35),
}


def _trill(age, beats):
    """Beak leads the peak of each recorded call by a few frames."""
    return max(strength * window(age, at - 0.085, at + 0.155, 0.081, 0.15) for at, strength in beats)


def _jump(age, start, duration):
    u = clamp((age - start) / duration)
    return 4 * u * (1 - u)


def _gesture(p, action, t):
    """Perform on top of the moving base pose, easing each joint in and out.

    Flight and sleep are handled by the springs in Animator. The remaining
    gestures have their own anchors for the feet, shoulders, gaze and beak.
    """
    if action == "tilt":
        return replace(p, gape=max(p.gape, _trill(t, ((0.71, 0.65),))))
    if action in ("dream", "doze"):
        at = 1.68 if action == "dream" else 1.28
        yawn = window(t, at - 0.245, at + 0.53, 0.25, 0.34)
        return replace(
            p,
            gape=max(p.gape, 0.87 * yawn),
            pitch=p.pitch - 0.33 * yawn * (1 - p.recline),
            bubble=p.bubble * (1 - yawn),
        )
    if action not in ("report", "stretch", "hop", "snuggle"):
        return p

    def over(weight, **joints):
        changes = {key: getattr(p, key) * (1 - weight) + value * weight for key, value in joints.items()}
        return replace(p, **changes)

    length = ACTIONS[action][1]
    if action == "report":
        # Brake, look at the message, three short calls, then a soft nod.
        chirp = _trill(t, ((0.34, 0.91), (0.64, 0.72), (0.98, 1)))
        fan = window(t, 0.09, 1.61, 0.42, 0.56)
        nod = window(t, 1.23, 1.82, 0.22, 0.36)
        sparkle = window(t, 0.20, 1.91, 0.26, 0.58)
        return over(
            window(t, 0, length, 0.20, 0.62),
            pitch=-0.42 - 0.21 * chirp + 0.83 * nod,
            look_y=-0.73 + 0.85 * nod,
            look_x=0.03,
            yaw=-0.12 + 0.33 * smooth((t - 0.90) / 0.74),
            torso=0.045,
            roll=7 - 16 * smooth((t - 0.62) / 0.62) + 4 * nod,
            bank=1.5 * fan - 1.5 * nod,
            gape=chirp,
            joy=0.94,
            closed=window(t, 1.18, 1.69, 0.13, 0.19),
            glint=sparkle,
            settle=0.051 * nod + 0.038 * window(t, 0, 0.33, 0.11, 0.22),
            left=0.87 * fan,
            right=0.92 * fan,
            flap_l=(24 + 18 * chirp) * fan,
            flap_r=(34 + 15 * chirp) * fan,
            flex_l=0.32 * fan * cos(19 * t - 0.8),
            flex_r=0.35 * fan * cos(19 * t - 0.63),
            leaves=p.leaves + 4.3 * sin(17 * t - 0.65) * fan - 4 * nod,
        )
    if action == "stretch":
        # Shoulders rise one at a time. The chest and collar follow the
        # inhale, and a short feather shake relaxes the folded wings.
        inhale = window(t, 0.24, 2.34, 0.86, 0.56)
        left = window(t, 0.17, 2.30, 0.91, 0.68)
        right = window(t, 0.47, 2.48, 0.81, 0.67)
        shake = window(t, 1.98, 2.96, 0.23, 0.44)
        wave = shake * sin((t - 2) * 21)
        return over(
            window(t, 0, length, 0.33, 0.51),
            yaw=0.06 + 0.34 * left - 0.38 * right + 0.095 * wave,
            torso=0.15 * left - 0.09 * right,
            pitch=0.28 - 0.99 * inhale + 0.22 * shake,
            roll=-4 - 14 * left + 27 * right + 7 * wave,
            bank=2.3 * (right - left) + wave,
            breath=-0.73 + 1.73 * inhale,
            settle=0.057 * (1 - inhale) * window(t, 0.02, 2.89, 0.25, 0.48),
            closed=window(t, 0.36, 2.45, 0.27, 0.36),
            gape=0.82 * window(t, 0.60, 1.81, 0.46, 0.50),
            joy=0.48,
            left=0.97 * left,
            right=0.99 * right,
            flap_l=61 * left + 2 * wave,
            flap_r=57 * right - 2 * wave,
            flex_l=0.41 * left * cos(t * 1.94),
            flex_r=0.38 * right * cos((t - 0.26) * 1.94),
            leaves=p.leaves - 4 * inhale + 6 * wave,
            ruffle=p.ruffle + 1.6 * wave,
        )
    if action == "hop":
        high = _jump(t, 0.23, 0.56)
        small = _jump(t, 0.99, 0.43)
        bounce = high + 0.64 * small
        down = (
            window(t, 0, 0.26, 0.16, 0.1)
            + window(t, 0.73, 1.02, 0.14, 0.15)
            + 0.82 * window(t, 1.37, 1.84, 0.14, 0.31)
        )
        fan = window(t, 0.15, 0.92, 0.28, 0.29) + 0.79 * window(t, 0.93, 1.55, 0.2, 0.23)
        return over(
            window(t, 0, length, 0.15, 0.64),
            yaw=0.29 - 0.61 * smooth((t - 0.67) / 0.43),
            torso=0.12 - 0.21 * smooth((t - 0.68) / 0.45),
            pitch=0.42 * down - 0.48 * bounce,
            roll=11 * high - 12 * small - 7 * down,
            bank=3.7 * high - 3.2 * small,
            hop=109 * bounce,
            feet=0.98 * high + 0.78 * small,
            settle=0.093 * down,
            left=0.89 * fan,
            right=0.92 * fan,
            flap_l=29 * bounce,
            flap_r=32 * bounce,
            flex_l=0.62 * fan * cos(t * 10.3 - 3.5),
            flex_r=0.62 * fan * cos(t * 10.3 - 3.3),
            joy=1,
            closed=window(t, 0.37, 1.45, 0.11, 0.15),
            gape=0.51 * bounce,
            glint=window(t, 0.19, 1.75, 0.3, 0.42),
            leaves=p.leaves + 6.8 * sin(9 * t - 0.75) * fan,
        )
    # A cheek-first nuzzle, a slow change of side, and a small contented sigh.
    affection = window(t, 0.19, 2.52, 0.49, 0.58)
    lean = 1 - 2 * smooth((t - 0.85) / 0.78)
    coo = _trill(t, ((0.62, 0.60), (0.86, 0.41), (1.16, 0.63)))
    return over(
        window(t, 0, length, 0.36, 0.56),
        yaw=0.34 * lean,
        torso=0.14 * lean,
        pitch=0.22 + 0.16 * affection - 0.19 * coo,
        roll=-18 * lean - 2.3 * sin(8.1 * t),
        bank=-2.3 * lean,
        joy=0.98,
        closed=window(t, 0.23, 2.26, 0.23, 0.32),
        gape=coo,
        affection=affection,
        settle=(0.059 + 0.015 * sin(11 * t)) * affection,
        left=0.13 * affection,
        right=0.17 * affection,
        leaves=p.leaves + 3.4 * lean + 2.8 * sin(9 * t - 0.7),
        ruffle=p.ruffle + sin(9 * t) * affection,
    )


@dataclass(slots=True)
class Spring:
    """Exact step for a critically damped joint with a piecewise constant target."""

    value: float = 0.0
    velocity: float = 0.0

    def move(self, target, dt, rate):
        offset = self.value - target
        b = self.velocity + rate * offset
        fade = exp(-rate * dt)
        self.value = target + (offset + b * dt) * fade
        self.velocity = (self.velocity - b * rate * dt) * fade
        return self.value


class Animator:
    """Sample the pet against monotonic time. No timer or Qt dependency.

    The input coordinates are centered on the face, in units of pet height.
    Moving nearby catches its attention. Parking the pointer does not keep
    it awake indefinitely. Hidden widgets don't run this animation loop.
    """

    def __init__(self):
        self.now = self.activity = 0.0
        self.attended = -100.0
        self._pointer = None
        self._dragging = False
        self._landed = -100.0
        self._takeoff = 0.0
        self._stretching_on_wake = False
        self.action = None
        self.begin = 0.0
        self.head_x, self.head_y = Spring(), Spring()
        self.eye_x, self.eye_y = Spring(), Spring()
        self.chest, self.focus = Spring(), Spring()
        self.flight, self.direction = Spring(), Spring()
        self.drowsy, self.recline, self.worried = Spring(), Spring(), Spring()
        self.petted = Spring()
        self.interval = 40
        self.pose = pose_at(0.0)
        self._outgoing = None
        self._blend_time = 0.0

    def play(self, action, now):
        """Explicit gestures interrupt the idle cycle."""
        if action is not None and action not in ACTIONS:
            raise ValueError(action)
        if action == "wave" and self.action == "wave" and now - self.begin < 1.52:
            return
        # Keep joint position continuous if a gesture is interrupted, even
        # when several buttons are pressed during a hop or while asleep.
        if self.action or self.pose.sleep > 0.12 or self.pose.left > 0.14 or self.pose.affection > 0.12:
            self._outgoing = self.pose
            self._blend_time = 0.42 if self.pose.recline > 0.25 else 0.29
        self.action = action
        self._stretching_on_wake = False
        self.begin = self.activity = now

    def step(self, now, *, state="watch", pointer=None, dragging=False, direction=0.0, petting=False):
        dt = clamp(now - self.now, 0.0, 0.3)
        self.now = now
        x, y = pointer or (0.0, 0.0)
        dist = hypot(x, y)
        if pointer is not None and self._pointer is not None and pointer != self._pointer:
            if dist < 2.12:
                self.attended = now
            if dist < 0.67:
                self.activity = now
        self._pointer = pointer
        if petting or dragging:
            if self.action or (self.pose.sleep > 0.15 and self._outgoing is None):
                self.play(None, now)
            self.activity = now
        if dragging and not self._dragging:
            self._takeoff = now
        if self._dragging and not dragging:
            self._landed = now
        self._dragging = dragging
        if self._stretching_on_wake and (state != "idle" or now - self.attended < 0.2):
            self.play(None, now)
        # Use the normal transition path, including the smooth hand-off to a
        # new interaction, but never emit a sound for a spontaneous gesture.
        elapsed = (now - self.activity) % 56.0
        if (
            not self.action
            and state == "idle"
            and 48.73 <= elapsed < 48.73 + dt
            and not dragging
            and not petting
            and now - self.attended > 5
        ):
            self.play("stretch", now)
            self._stretching_on_wake = True
        age = now - self.begin
        if self.action and age >= ACTIONS[self.action][1]:
            self.action = None
            self._stretching_on_wake = False
            self.activity = now
        action = self.action
        routine = (now - self.activity) % 56.0
        sleeping = state == "idle" and not action and 14.0 < routine < 48.0
        asleep = sleeping and 26.0 < routine < 44.0
        if action in ("doze", "dream"):
            sleeping = age < ACTIONS[action][1] - 0.62
            asleep = action == "dream" and 0.93 < age < 5.89
        drowsy = self.drowsy.move(float(sleeping), dt, 7.0 if sleeping else 13.0)
        back = self.recline.move(float(asleep), dt, 6.5 if asleep else 10.0)
        pet = self.petted.move(float(petting), dt, 17.0)
        concern = state == "error" and now - self.activity > 1.3 and not action
        worry = self.worried.move(float(concern), dt, 9.5)
        flight = dragging or (action == "fly" and 0.07 < age < 2.62)
        airborne = self.flight.move(float(flight), dt, 13.2 if flight else 12.8)
        if action == "fly":
            self._takeoff = self.begin + 0.04
            direction = 0.74 * sin((age - 0.3) * 2.7)
        bank = self.direction.move(direction if flight else 0.0, dt, 14.0)
        landing = window(now - self._landed, 0.15, 0.54, 0.13, 0.23)
        if action == "fly":
            landing = window(age, 2.77, 3.14, 0.13, 0.21)
        joy = window(age, 0.0, 1.98, 0.235, 0.48) if action == "wave" else 0.0
        # The eyes lead the head. The chest follows more slowly and the
        # feet stay on the ground until a real takeoff.
        attention = 0.0
        target_x = target_y = tilt = 0.0
        if pointer is not None:
            attention = (1.0 - smooth((dist - 1.04) / 1.08)) * smooth((5.1 - (now - self.attended)) / 2.4)
            target_x = tanh(x / 0.52)
            target_y = tanh(y / 0.51)
        if action == "tilt":
            attention = window(age, 0.01, 2.62, 0.25, 0.45)
            target_x = 0.53 - 0.98 * smooth((age - 1.37) / 0.46)
            target_y = -0.28 + 0.40 * smooth((age - 1.38) / 0.25)
            tilt = window(age, 0.03, 2.53, 0.44, 0.36) * (1.34 - 2.48 * smooth((age - 1.40) / 0.48))
        elif attention <= 0.002 and not action:
            # Two occasional glances separated by long rests.
            idle = (now - self.activity) % 23.8
            a = window(idle, 3.98, 6.51, 0.56, 0.75)
            b = window(idle, 11.47, 13.6, 0.37, 0.69)
            attention = max(a, b)
            target_x = -0.55 if a > b else 0.80
            target_y = -0.23 if a > b else 0.26
            tilt = 0.35 * b
        hx = self.head_x.move(target_x, dt, 14.5)
        hy = self.head_y.move(target_y, dt, 14.0)
        follow = self.focus.move(attention, dt, 16.0)
        body_x = self.chest.move(target_x, dt, 7.7)
        eyes = (
            self.eye_x.move(target_x * attention, dt, 43.0),
            self.eye_y.move(target_y * attention, dt, 43.0),
        )
        pose = pose_at(
            now,
            (hx, hy),
            joy,
            drowsy,
            worry,
            airborne,
            bank,
            tap_age=age,
            focus=follow,
            stroking=pet,
            recline=back,
            eyes=eyes,
            chest_x=body_x,
            curiosity=tilt,
            landing=landing,
            wing_time=now - self._takeoff,
        )
        if action:
            pose = _gesture(pose, action, age)
        if self._outgoing is not None:
            u = smooth(age / self._blend_time)
            if u >= 1.0:
                self._outgoing = None
            else:
                joints = {
                    f.name: (1.0 - u) * getattr(self._outgoing, f.name) + u * getattr(pose, f.name)
                    for f in fields(Pose)
                }
                joints["time"] = now
                pose = Pose(**joints)
        # Run fast while interacting or blinking, then return to a quiet idle.
        moving = (
            action
            or self._outgoing is not None
            or petting
            or dragging
            or abs(self.focus.velocity) > 0.05
            or now - self.attended < 0.38
            or now - self._landed < 0.65
        )
        changing = any(
            abs(j.velocity) > 0.06
            for j in (self.head_x, self.head_y, self.recline, self.petted, self.drowsy, self.worried)
        )
        blinking = pose.sleep < 0.97 and (blink_at(now + 0.055) or blink_at(now))
        self.interval = 20 if moving or blinking else (30 if changing else (65 if drowsy > 0.96 else 48))
        self.pose = pose
        return pose
