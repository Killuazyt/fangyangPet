"""Articulated cel model for the user-provided Rowlet.

All drawings use a common 1,000-unit bird space. The face is projected onto
a curved volume, the feet are planted independently, and tucked and open
wings share a continuous shoulder. See assets/art/rowlet-key.png for the
neutral key drawing. Layer names are also used by the PSD exporter.
"""

from __future__ import annotations

from functools import lru_cache
from math import sin, cos, radians

from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QColor, QPainter, QPainterPath, QLinearGradient, QRadialGradient, QBrush, QPen

from .motion import Pose, clamp, smooth

OUTLINE = "#634239"
SOFT = "#895444"
FACELINE = "#79574f"
LIP = "#6c4944"
GREEN = "#225444"
GROUND = 966.0
WIDTH = 2120.0
HEIGHT = 1250.0
BASE = 1166.0
DESKTOP_SIZE = (292, 172)

# Farthest to nearest. Accessory effects are independent of the character.
LAYERS = (
    "contact",
    "tail",
    "body",
    "belly",
    "footL",
    "footR",
    "wingL",
    "wingR",
    "face",
    "blushL",
    "eyeL",
    "lidL",
    "blushR",
    "eyeR",
    "lidR",
    "mouth",
    "lowerBill",
    "upperBill",
    "breathBubble",
    "dew",
    "bowShadow",
    "leafL",
    "leafR",
    "sparkles",
    "heart",
    "question",
)


@lru_cache(maxsize=300)
def ink(code):
    return QColor(code)


def grad(x, y, u, v, *stops):
    gradient = QLinearGradient(x, y, u, v)
    for at, shade in stops:
        gradient.setColorAt(at, ink(shade))
    return QBrush(gradient)


def area(x, y, r, *stops):
    gradient = QRadialGradient(x, y, r)
    for at, shade in stops:
        gradient.setColorAt(at, ink(shade))
    return QBrush(gradient)


def curve(x, y, *pieces):
    path = QPainterPath(QPointF(x, y))
    for piece in pieces:
        if len(piece) == 6:
            path.cubicTo(*piece)
        elif len(piece) == 4:
            path.quadTo(*piece)
        else:
            path.lineTo(*piece)
    return path


def region(x, y, *pieces):
    path = curve(x, y, *pieces)
    path.closeSubpath()
    return path


def color(tint):
    return ink(tint) if isinstance(tint, str) else tint


def paint(p, path, fill, edge=None, weight=5.0):
    if fill is not None:
        p.fillPath(path, color(fill))
    if edge and weight > 0:
        p.strokePath(
            path,
            QPen(
                color(edge), weight, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
            ),
        )


def oval(p, x, y, rx, ry, fill, edge=None, weight=4.0):
    path = QPainterPath()
    path.addEllipse(QPointF(x, y), rx, ry)
    paint(p, path, fill, edge, weight)


def patch(p, path, tx, ty, fill):
    p.save()
    p.translate(tx, ty)
    paint(p, path, fill)
    p.restore()


def mix(a, b, u):
    return a + (b - a) * u


@lru_cache(maxsize=1)
def body_path():
    return region(
        0,
        0,
        (226, -1, 395, 140, 449, 332),
        (471, 408, 479, 488, 476, 561),
        (474, 800, 281, 944, 0, 944),
        (-286, 944, -473, 802, -476, 561),
        (-479, 488, -471, 408, -449, 332),
        (-395, 140, -226, -1, 0, 0),
    )


@lru_cache(maxsize=1)
def sand():
    return area(
        -177, 122, 928, (0, "#ffdcaf"), (0.30, "#f6c9a4"), (0.63, "#efbf9e"), (0.84, "#e9b495"), (1, "#d69d87")
    )


def ground(p, pose):
    p.save()
    p.translate(0, GROUND + 2)
    fade = clamp(1.0 - pose.hop / 152.0)
    p.setOpacity(fade)
    p.save()
    p.scale(1.0 + 0.52 * pose.recline, 0.124 + 0.049 * pose.recline)
    oval(
        p,
        0,
        0,
        416,
        416,
        area(0, 0, 416, (0, "#77432c30"), (0.44, "#58432c28"), (0.75, "#225b3b25"), (1, "#005b3b25")),
    )
    p.restore()
    # Contact darkens directly underneath the toes, then lifts with the hop.
    p.scale(1.0, 0.18)
    if pose.recline > 0.025:
        p.setOpacity(0.67 * pose.recline)
        for s in (-1, 1):
            oval(p, 460 * s, -22, 300, 198, area(460 * s, -22, 271, (0, "#65312922"), (1, "#00312922")))
    p.setOpacity(fade * fade * (1.0 - pose.recline))
    for x in (-113.0, 147.0):
        oval(p, x, 0, 109, 109, area(x, 0, 109, (0, "#80362320"), (1, "#00362320")))
    p.restore()


def tail(p, pose):
    """A green tail peeks out under the rump when Rowlet sits back."""
    if pose.recline < 0.03:
        return
    p.save()
    p.translate(43, 844 + 112 * pose.recline)
    p.rotate(-4.0 - 2.5 * pose.breath)
    paint(
        p,
        region(-83, -106, (-71, -13, 3, 35, 42, 53), (84, 23, 129, -54, 124, -119)),
        grad(21, -56, 15, 56, (0, "#236353"), (1, "#27a478")),
        GREEN,
        5.1,
    )
    p.restore()


def feet(p, pose, s):
    p.save()
    push = pose.feet
    r = pose.recline
    toe = (1.0 - 0.64 * s) * pose.breath * r
    p.translate(
        (130 + 59 * r) * s + 17 + 23 * pose.torso * push,
        GROUND - 42 - pose.hop + 10 * push - (124 + 17 * s) * r - 3 * toe,
    )
    p.rotate(-s * (4.0 + 17.0 * push - 28 * r) + pose.bank + 2.4 * toe)
    p.scale(1.0 - s * 0.105 * pose.torso + 0.14 * r, 1.0 + 0.39 * push + 0.52 * r)
    if r > 0.005:
        # Lifted, curling soles are visible only when lying on the back.
        p.save()
        p.scale(1.0, r)
        sole = region(
            -48,
            0,
            (-47, 19, -30, 76, -18, 106),
            (-12, 117, 11, 121, 32, 104),
            (42, 96, 39, 84, 22, 71),
            (21, 46, 37, 21, 46, 2),
        )
        patch(p, sole, 1, 5, "#3b82463f")
        paint(p, sole, grad(-28, 16, 33, 96, (0, "#c9583e"), (0.84, "#ff8a4d")), LIP, 4.0)
        paint(
            p,
            region(-34, 16, (-23, 20, 14, 20, 36, 12), (12, 52, 7, 68, 13, 84), (-4, 91, -18, 58, -34, 16)),
            "#91a74435",
        )
        p.restore()
    # Two round toes appear in front of the belly. Their lowest point stays
    # level on the floor as the breast moves to breathe.
    shape = region(
        -51,
        3,
        (-54, -17, -31, -23, -3, -16),
        (22, -23, 51, -19, 49, 2),
        (48, 18, 30, 41, 18, 41),
        (9, 41, 0, 36, -3, 27),
        (-7, 36, -13, 43, -21, 43),
        (-35, 43, -51, 20, -51, 3),
    )
    patch(p, shape, 1, -5, "#335a2b38")
    paint(p, shape, grad(0, -22, 0, 45, (0, "#da653d"), (0.5, "#fe904d"), (1, "#fa8247")), OUTLINE, 5.2)
    paint(p, region(-3, 30, (1, 14, 0, -4, -9, -17), (-1, -16, 8, -6, -3, 30)), "#874334")
    paint(p, region(-42, -4, (-39, -11, -27, -12, -21, -10), (-25, -9, -37, -6, -42, -4)), "#b6ffbc79")
    if r > 0.05:
        p.setOpacity(r)
        for fx in (-25, 21):
            paint(
                p,
                region(
                    fx - 15, 26, (fx - 6, 20, fx + 10, 25, fx + 11, 36), (fx + 5, 46, fx - 8, 42, fx - 15, 26)
                ),
                "#bbac4c36",
            )
    p.restore()


def body(p, pose):
    path = body_path()
    paint(p, path, sand(), OUTLINE, 7.2)
    p.save()
    p.setClipPath(path, Qt.ClipOperation.IntersectClip)
    # Warm reflected light along the outer edge, with a short tapered catchlight.
    paint(
        p,
        region(
            -452,
            316,
            (-432, 132, -223, -64, 99, -5),
            (-43, 1, -281, 70, -391, 247),
            (-405, 267, -413, 292, -452, 316),
        ),
        grad(-350, 49, -245, 315, (0, "#fff2cb"), (0.63, "#56ffdda8"), (0.88, "#00ffdda8")),
    )
    paint(
        p,
        region(
            -298,
            170,
            (-277, 137, -222, 103, -207, 106),
            (-197, 115, -245, 145, -267, 159),
            (-287, 170, -304, 179, -298, 170),
        ),
        "#9afff2c9",
    )
    paint(
        p, region(-313, 188, (-308, 179, -302, 178, -301, 181), (-300, 186, -317, 201, -313, 188)), "#9affefc9"
    )
    # The shaded arc describes a continuous ball, even with both wings raised.
    paint(
        p,
        region(
            301,
            34,
            (401, 153, 458, 315, 445, 487),
            (438, 755, 182, 907, -201, 870),
            (-421, 827, -541, 680, -562, 509),
            (-570, 1090),
            (661, 1090),
            (614, 20),
        ),
        grad(-302, 898, 354, 353, (0, "#cca08aa2"), (0.61, "#a1a66160"), (1, "#2649436b")),
    )
    p.restore()


def belly(p, pose):
    p.save()
    p.setClipPath(body_path(), Qt.ClipOperation.IntersectClip)
    x = 147 * pose.torso
    p.translate(x, -111 * pose.recline)
    flap = pose.ruffle * 5
    patch_shape = region(
        -514,
        676,
        (-424, 631, -300, 587, -258, 666),
        (-239, 776, -177, 837, -143, 740 + flap),
        (-122, 817, -44, 803, -26, 715),
        (-34, 675, 41, 673, 74, 718),
        (139, 785, 171, 787, 189, 722 - flap),
        (208, 795, 251, 789, 262, 677),
        (323, 615, 402, 634, 514, 660),
        (564, 1182),
        (-569, 1182),
    )
    # White belly with a broken edge of light along the lower plumage.
    paint(p, patch_shape, grad(-65, 721, 0, 937, (0, "#ecdee4"), (0.45, "#fcf4f3"), (1, "#f1e8f2")), SOFT, 4.0)
    p.setClipPath(patch_shape, Qt.ClipOperation.IntersectClip)
    p.translate(0, 104 * pose.recline)
    paint(
        p,
        region(
            -511,
            608,
            (-378, 812, -291, 869, -126, 886),
            (-99, 889, -64, 886, -24, 873),
            (-40, 890, -56, 897, -90, 905),
            (-37, 907, 3, 900, 58, 866),
            (47, 880, 29, 899, 6, 907),
            (183, 905, 335, 828, 406, 687),
            (525, 776),
            (411, 1040),
            (-530, 1012),
        ),
        grad(-274, 809, 278, 924, (0, "#d8c7cf"), (0.40, "#e9dbe3"), (1, "#cbbccd")),
    )
    for fx, fy in ((37, 828), (51, 838), (63, 846), (-223, 839), (-208, 850), (-195, 858)):
        paint(
            p,
            region(
                fx,
                fy,
                (fx + 1, fy - 7, fx + 10, fy - 14, fx + 17, fy - 16),
                (fx + 15, fy - 11, fx + 5, fy - 1, fx, fy),
            ),
            "#ab958b97",
        )
    p.restore()
    # Re-ink the outside contour after clipping the white feathers.
    paint(p, body_path(), None, OUTLINE, 7.2)


def wing(p, pose, s):
    """Unfurl three primary feathers from a single rounded, tucked wing.

    The intermediate drawing is a partly spread fan pointing downward.
    Extend from the shoulder first, then turn the wrist to beat or wave.
    The green markings follow the wrist through that same arc.
    """
    opening = pose.right if s > 0 else pose.left
    lift = pose.flap_r if s > 0 else pose.flap_l
    flex = pose.flex_r if s > 0 else pose.flex_l
    p.save()
    p.scale(s, 1)
    turn = pose.torso * s
    wobble = pose.ruffle * (1.0 - opening)
    inside = 263 + 82 * turn
    tip = 319 + 47 * turn
    tip_y = 839 + wobble * 4 - 39 * turn
    fan_out = smooth((opening - 0.27) / 0.67)
    # First lift the closed outer contour. As the wrist turns, reveal the
    # fan from beneath it. Match the tangents on the inner elbow throughout.
    loosen = smooth(opening / 0.285)
    release = smooth((opening - 0.19) / 0.40)
    tilt = radians(33.0 * (1.0 - fan_out) - lift * smooth((opening - 0.29) / 0.55))
    ca, sa = cos(tilt), sin(tilt)
    span = (0.56 + 0.44 * fan_out) * (1.0 - 0.22 * pose.recline)
    breadth = 0.58 + 0.42 * fan_out
    # Carry the wing past the shoulder before rotating it overhead. Larger
    # feathers travel farther, with more give on the outer trailing edge.
    forward = 48 * smooth((lift - 15) / 44) * fan_out
    bend = 49 * flex * fan_out

    def unfurl(bx, by, weight=1.0):
        dx, dy = (bx - 378) * span, (by - 483) * breadth
        dy += bend * smooth((bx - 410) / 530) * (0.78 + 0.37 * smooth((by - 370) / 330))
        ux = 378 + dx * ca - dy * sa + forward
        uy = 483 + dx * sa + dy * ca
        return mix(bx, ux, weight), mix(by, uy, weight) + 16 * pose.recline

    def feather(x, y):
        ux, uy = unfurl(x, y)
        return mix(411 + 44 * turn, ux, release), mix(671, uy, release)

    def mark(x, y):
        # A little negative space between the green and the upper contour
        # survives even when an outstretched wing is foreshortened.
        return feather(667 + (x - 667) * 0.935, 531 + (y - 531) * 0.865)

    closed = (
        (482, 414),
        (518 + 4 * wobble, 561),
        (450, 711),
        (418, 782),
        (tip + 60, tip_y - 23),
        (tip + 24, tip_y - 7),
        (tip + 7, tip_y),
        (tip - 6, tip_y + 4),
        (tip - 18, tip_y - 4),
        (tip - 32, tip_y - 13),
        (inside + 5, tip_y - 47),
        (inside - 2, tip_y - 87),
        (inside - 5, tip_y - 105),
        (inside - 7, tip_y - 129),
        (inside - 6, tip_y - 150),
        (inside - 5, tip_y - 173),
        (inside - 1, 616),
        (inside + 4, 595),
    )
    lifted = (
        (510, 390),
        (598, 527),
        (575, 651),
        (563, 716),
        (533, 759),
        (497, 780),
        (480, 790),
        (455, 799),
        (431, 798),
        (406, 797),
        (388, 780),
        (368, 753),
        (353, 733),
        (342, 711),
        (335, 690),
        (325, 661),
        (320, 640),
        (315, 622),
    )
    unfolded = (
        (547, 292, 0.39),
        (841, 260),
        (899, 353),
        (926, 396),
        (826, 450),
        (735, 477),
        (793, 488),
        (898, 541),
        (901, 580),
        (902, 630),
        (782, 650),
        (701, 638),
        (758, 690),
        (808, 759),
        (771, 790),
        (734, 822),
        (556, 796, 0.84),
        (408, 721, 0.19),
    )
    pts = []
    for (ax, ay), (mx, my), point in zip(closed, lifted, unfolded):
        bx, by = unfurl(*point)
        x = mix(ax, mx + 0.36 * turn * (my - 520), loosen)
        y = mix(ay, my, loosen)
        pts.append((mix(x, bx, release), mix(y, by, release)))
    leading = QPainterPath(QPointF(439, 301))
    for i in range(0, len(pts), 3):
        leading.cubicTo(*pts[i], *pts[i + 1], *pts[i + 2])
    whole = QPainterPath(leading)
    ex, ey = pts[-1]
    # Round the inner elbow by following the last flight feather's tangent.
    shoulder_x = ex + (ex - pts[-2][0]) * mix(1, 0.24, release)
    shoulder_y = ey + (ey - pts[-2][1]) * mix(1, 0.24, release)
    inner_x = mix(295, 305, release)
    inner_y = mix(474, 578 - 58 * pose.recline, release)
    whole.cubicTo(shoulder_x, shoulder_y, inner_x, inner_y, 324, 370)
    whole.cubicTo(354, 319, 384, 293, 439, 301)
    whole.closeSubpath()
    # Fade contact at the moment the wing clears the flank.
    reach = smooth(opening / 0.345)
    if reach < 1:
        p.save()
        p.setClipPath(body_path(), Qt.ClipOperation.IntersectClip)
        p.setOpacity(1.0 - reach)
        p.setClipRect(QRectF(166, 609, 371, 365), Qt.ClipOperation.IntersectClip)
        patch(p, whole, -6, 8, "#4775434d")
        p.restore()
    base = QBrush(sand())
    base.setTransform(base.transform().scale(s, 1))
    paint(p, whole, base)
    p.save()
    p.setClipPath(whole, Qt.ClipOperation.IntersectClip)
    if reach < 1:
        fill_shadow = region(
            463,
            422,
            (490, 594, 418, 716, tip + 14, tip_y - 62),
            (tip - 8, tip_y - 44, inside + 7, tip_y - 111, inside - 12, 566),
            (inside - 96, 952),
            (515, 1066),
            (661, 583),
        )
        p.setOpacity(1.0 - reach)
        paint(p, fill_shadow, grad(253, 444, 386, 877, (0, "#009c544b"), (0.45, "#60af685b"), (1, "#b8ad6a60")))
    if opening > 0.315:
        p.setOpacity(smooth((opening - 0.315) / 0.225))
        # Soft rim from the key light and a peach underside. The masks
        # follow the fan rather than floating over the surrounding plumage.
        rim = region(
            *feather(485, 363),
            (*feather(593, 290), *feather(804, 247), *feather(861, 340)),
            (*feather(763, 280), *feather(571, 359), *feather(485, 363)),
        )
        paint(
            p,
            rim,
            grad(
                *feather(502, 334),
                *feather(839, 334),
                (0, "#00ffefd2"),
                (0.56, "#83fff0cc" if s < 0 else "#50fff0d0"),
                (1, "#12ffdeaf"),
            ),
        )
        underside = region(
            *feather(411, 684),
            (*feather(554, 736), *feather(728, 794), *feather(767, 704)),
            (*feather(838, 848), *feather(583, 873), *feather(411, 684)),
        )
        paint(p, underside, grad(*feather(408, 685), *feather(680, 734), (0, "#00b76555"), (1, "#30b76555")))
        # The tips cast a narrow shadow onto the next feather.
        shade = region(
            *feather(683, 638),
            (*feather(705, 666), *feather(776, 747), *feather(734, 753)),
            (*feather(676, 769), *feather(562, 748), *feather(396, 704)),
            (*feather(556, 882), *feather(720, 919), *feather(908, 788)),
            (*feather(882, 713), *feather(788, 638), *feather(683, 638)),
        )
        paint(p, shade, "#43ad6157")
        fan = region(
            *mark(504, 393),
            (*mark(616, 331), *mark(818, 308), *mark(812, 350)),
            (*mark(807, 392), *mark(682, 435), *mark(614, 453)),
            (*mark(680, 464), *mark(810, 528), *mark(812, 559)),
            (*mark(811, 597), *mark(710, 601), *mark(602, 574)),
            (*mark(652, 610), *mark(743, 701), *mark(703, 719)),
            (*mark(647, 736), *mark(526, 671), *mark(485, 604)),
            (*mark(522, 629), *mark(579, 615), *mark(585, 603)),
            (*mark(551, 578), *mark(506, 529), *mark(499, 506)),
            (*mark(530, 520), *mark(588, 524), *mark(606, 511)),
            (*mark(551, 465), *mark(514, 424), *mark(504, 393)),
        )
        paint(
            p,
            fan,
            grad(*mark(636, 317), *mark(623, 724), (0, "#60cda6"), (0.56, "#34b389"), (1, "#219275")),
            "#38614e",
            3.8,
        )
        p.setClipPath(fan, Qt.ClipOperation.IntersectClip)
        gloss = region(
            *mark(497, 388),
            (*mark(589, 340), *mark(789, 299), *mark(813, 348)),
            (*mark(745, 319), *mark(580, 403), *mark(497, 411)),
        )
        paint(p, gloss, "#63abefd1")
        for x, y in ((614, 453), (602, 574)):
            paint(
                p,
                region(
                    *mark(x, y),
                    (*mark(x + 67, y - 10), *mark(x + 149, y + 47), *mark(x + 173, y + 79)),
                    (*mark(x + 121, y + 45), *mark(x + 69, y + 25), *mark(x, y)),
                ),
                "#4514775d",
            )
    p.restore()
    paint(p, leading, None, OUTLINE, 6.1)
    if release > 0.01:
        # Continue the trailing edge across the white feathers, taper at
        # the crease where the raised wing meets the shoulder.
        p.save()
        p.setOpacity(release)
        edge = QPainterPath(QPointF(ex, ey))
        edge.cubicTo(shoulder_x, shoulder_y, inner_x, inner_y, 324, 370)
        steps = [edge.pointAtPercent((0.30 + 0.30 * pose.recline) * i / 7.0) for i in range(8)]
        crease = QPainterPath(steps[0] + QPointF(2.7, -2.0))
        for sign in (1, -1):
            for i in range(1, 8) if sign == 1 else reversed(range(7)):
                crease.lineTo(steps[i] + QPointF(2.7, -2.0) * (sign * (1.0 - (i / 7.0) ** 3)))
        paint(p, crease, OUTLINE)
        p.restore()
    if turn < -0.03:
        p.save()
        p.setOpacity(smooth((-turn - 0.03) / 0.39) * (1.0 - reach))
        for fx, fy in ((372, 276), (363, 289), (354, 301)):
            paint(
                p,
                region(
                    fx,
                    fy,
                    (fx + 13, fy + 6, fx + 17, fy + 22, fx + 18, fy + 29),
                    (fx + 13, fy + 15, fx, fy + 8, fx, fy),
                ),
                "#bd976554",
            )
        p.restore()
    if reach < 1:
        p.save()
        p.setOpacity(1.0 - reach)
        offset = 26 * turn
        p.translate(offset + 1.5 * wobble, 0)
        paint(p, region(403, 510, (439, 574, 427, 712, 344, 776), (424, 705, 432, 581, 403, 510)), "#b08a5444")
        vx, vy = pts[-2]
        p.translate(-offset - 1.4 * wobble, 0)
        paint(
            p,
            region(
                ex - 3,
                ey + 2,
                (
                    ex + ex - vx - 3,
                    ey + ey - vy,
                    ex + ex - vx,
                    ey + ey - vy,
                    ex + ex - vx + 4,
                    ey + ey - vy - 8,
                ),
                (ex + ex - vx + 1, ey + ey - vy + 6, ex + 5, ey - 3, ex + 3, ey + 2),
            ),
            OUTLINE,
        )
        p.restore()
    p.restore()


def face_transform(p, pose):
    # The face and chest turn on separate axes. Keep the cheeks on the head
    # volume even at the extreme diagonal pointer angles.
    q = pose.yaw
    up = max(0.0, -pose.pitch)
    p.translate(
        q * (151 - 12 * up),
        347 + 52 * pose.pitch + 26 * q * q - 0.90 * q * pose.roll + 7 * abs(q) - 40 * pose.recline,
    )
    p.rotate(pose.roll)
    p.scale(1.0 - 0.21 * q * q - 0.084 * up, 1.0 - 0.058 * abs(pose.pitch) - 0.073 * up)


def disk(p, pose):
    def pos(x, y):
        return x - 0.143 * pose.yaw * x * x / 378, y - 0.066 * pose.pitch * y * y / 225

    d = region(
        *pos(0, -137),
        (*pos(-41, -196), *pos(-105, -225), *pos(-171, -224)),
        (*pos(-282, -223), *pos(-373, -126), *pos(-373, 9)),
        (*pos(-373, 131), *pos(-291, 235), *pos(-170, 235)),
        (*pos(-94, 235), *pos(-34, 204), *pos(0, 163)),
        (*pos(39, 211), *pos(99, 235), *pos(168, 235)),
        (*pos(283, 235), *pos(373, 139), *pos(373, 11)),
        (*pos(373, -117), *pos(284, -220), *pos(174, -224)),
        (*pos(109, -228), *pos(43, -198), *pos(0, -137)),
    )
    patch(p, d, 3, 7, "#2a7d4338")
    paint(
        p, d, grad(-51, -211, 53, 256, (0, "#fffefe"), (0.50, "#fcf6f6"), (0.91, "#f8f0f2"), (1.0, "#eee3ed"))
    )
    p.save()
    p.setClipPath(d, Qt.ClipOperation.IntersectClip)
    p.translate(0, -3 * pose.ruffle)
    # Cool reflected light under the lobe, warm reflected light above.
    paint(
        p,
        region(
            *pos(-396, 26),
            (*pos(-338, 196), *pos(-156, 284), *pos(0, 160)),
            (*pos(92, 242), *pos(313, 246), *pos(378, 25)),
            (450, 318),
            (-445, 332),
        ),
        grad(-308, 128, 294, 196, (0, "#55d7c2cd"), (1.0, "#9bcbb8cd")),
    )
    paint(
        p,
        region(
            *pos(-380, -29),
            (*pos(-333, -230), *pos(-112, -249), *pos(0, -137)),
            (*pos(-82, -277), *pos(-340, -277), *pos(-380, -29)),
        ),
        "#ffffff",
    )
    p.restore()
    paint(p, d, None, FACELINE, 5.6)


def freckles(p, pose, s):
    p.save()
    p.translate(s * 247 - 26 * pose.yaw, 87 + pose.pitch * 7)
    p.scale(1.0 - 0.145 * s * pose.yaw, 0.61)
    p.scale(1.0 + 0.22 * pose.affection, 1.0 + 0.31 * pose.affection)
    glow = area(0, 0, 92, (0, "#71ff8989"), (0.48, "#44ff9a99"), (1, "#00ffbcaa"))
    oval(p, 0, 0, 93, 93, glow)
    p.scale(1.0, 1.0 / 0.61)
    p.setOpacity(0.74 + 0.15 * pose.joy + 0.23 * pose.affection)
    for i in (-1, 0, 1):
        p.save()
        p.translate(i * 16, 4 - 2 * s * i)
        p.rotate(36 + 7 * i)
        oval(p, 0, 0, 2.65, 11.7 - 2 * abs(i), "#e88b88")
        p.restore()
    p.restore()


def eye_location(p, pose, s):
    p.translate(180 * s - 13 * pose.yaw, 2 + 6 * pose.pitch)
    p.scale(1.0 - 0.126 * s * pose.yaw, 1.0)
    p.rotate(-s * 2.0)


def eye(p, pose, s):
    # The upper and lower lids meet along a curved seam. Clip the corneal
    # reflections to that moving aperture; a half blink keeps rounded corners.
    c = pose.closed
    if c > 0.988:
        return
    p.save()
    eye_location(p, pose, s)
    follow = 1.0 - smooth(c)
    p.translate((11 * pose.look_x + 3.5 * pose.yaw) * follow, 10 * pose.look_y * follow)
    rx = 61.0 + 2 * pose.worry
    ry = 87.0
    if c < 0.005 and pose.worry < 0.005:
        iris = QPainterPath()
        iris.addEllipse(QPointF(), rx, ry)
    else:
        end = c * (12 + 5 * pose.sleep)
        crown = mix(-ry, -10.0, c)
        base = mix(ry, 3.0, c**1.22)
        upper = mix(-0.552 * ry, -8, c)
        lower = mix(0.552 * ry, 6, c)
        inner = mix(rx * 0.552, 30, c)
        outer = mix(rx, 53, c)
        tilt = s * pose.worry * 18 * (1.0 - c)
        iris = region(
            -rx,
            end - tilt,
            (-outer, upper - tilt, -inner, crown - tilt, 0, crown),
            (inner, crown + tilt, outer, upper + tilt, rx, end + tilt),
            (outer, lower + tilt, inner, base, 0, base),
            (-inner, base, -outer, lower - tilt, -rx, end - tilt),
        )
        p.setOpacity(1.0 - smooth((c - 0.88) / 0.11))
    patch(p, iris, 0, 4, "#c2ffffff")
    paint(p, iris, grad(2, -50, 1, 84, (0, "#3e3031"), (0.45, "#4a3535"), (1, "#69473f")), "#372a2a", 3.3)
    p.setClipPath(iris, Qt.ClipOperation.IntersectClip)
    p.rotate(-0.32 * pose.roll)
    p.save()
    p.translate(6 - 5 * pose.look_x, 47 - 3 * pose.look_y - 7 * c)
    p.rotate(-24)
    oval(p, 0, 0, 31, 20, grad(-16, -18, 6, 19, (0, "#a0757ea4"), (1, "#d19b9ec7")))
    oval(p, -19, 5, 7.4, 6.1, "#9bafc9ea")
    p.restore()
    p.translate(15 - 3 * pose.look_x, -42 - 3 * pose.look_y + 5 * c)
    p.rotate(-19)
    oval(p, 0, 0, 19.5, 26, "#fffefe")
    p.restore()


def lid(p, pose, s):
    if pose.closed < 0.72:
        return
    p.save()
    eye_location(p, pose, s)
    p.setOpacity(smooth((pose.closed - 0.72) / 0.22))
    p.translate(0, 11 + 5 * pose.sleep)
    p.rotate(-s * (3 + 2 * pose.sleep))
    smile = max(pose.joy, pose.sleep)
    rise = 16 + 12 * smile
    p.scale(1.0 - 0.25 * (1.0 - pose.closed), 1.0)
    paint(
        p,
        region(
            -65,
            6,
            (-48, -rise, 24, -rise - 7, 63, 4),
            (70, 10, 62, 14, 56, 12),
            (12, -4 * smile - 3, -26, -4, -61, 14),
            (-68, 17, -69, 13, -65, 6),
        ),
        "#37292e",
    )
    p.restore()


def mouth(p, pose):
    if pose.gape < 0.01:
        return
    g = pose.gape
    p.save()
    p.setOpacity(smooth(g / 0.13))
    mouth_shape = region(
        -71,
        31,
        (-54, -27, 45, -36, 71, 31),
        (69, 55 + 8 * g, 52, 83 + 7 * g, 1, 83 + 7 * g),
        (-44, 83 + 7 * g, -67, 55 + 8 * g, -71, 31),
    )
    paint(p, mouth_shape, "#542e3e", LIP, 3.0)
    paint(p, region(-53, 56, (-27, 26, 31, 28, 54, 58), (48, 81, -45, 81, -53, 56)), "#ee8590")
    p.restore()


def lower_bill(p, pose):
    p.save()
    g = pose.gape
    p.translate(0, 29 * g)
    p.scale(1.0 - 0.10 * g, 1.0 - 0.17 * g)
    beak = region(
        -74,
        41,
        (-72, 79, -30, 130, -1, 131),
        (30, 131, 66, 81, 74, 41),
        (44, 19 + 20 * g, -35, 21 + 18 * g, -74, 41),
    )
    patch(p, beak, 0, 6, "#1c663239")
    paint(p, beak, grad(1, 40, 5, 130, (0, "#cf5742"), (0.44, "#ff8147"), (1, "#ff9a55")), LIP, 5.0)
    paint(p, region(-56, 76, (-47, 85, -33, 97, -22, 113), (-41, 103, -55, 85, -56, 76)), "#77ffe298")
    p.restore()


def upper_bill(p, pose):
    p.save()
    g = pose.gape
    edge = 39 - 4 * g
    lip = 76 - 84 * g
    seam = 0.25 * edge + 0.75 * lip - 6
    shape = region(
        -74,
        edge,
        (-78, -33, -41, -102, -1, -105),
        (40, -106, 78, -31, 74, edge),
        (45, lip, -36, lip, -74, edge),
    )
    if g < 0.02:
        patch(p, shape, 3, 5, "#21522736")
    paint(p, shape, grad(-37, -55, 39, 56, (0, "#fffaf5"), (0.78, "#f9eeea"), (1, "#ecdbdc")), LIP, 5.2)
    paint(
        p,
        region(
            17,
            seam + 1,
            (16, seam - 17, 13, seam - 44, 17, seam - 42),
            (21, seam - 37, 22, seam - 12, 22, seam),
        ),
        SOFT,
    )
    paint(p, region(-47, -24, (-46, -48, -28, -76, -22, -65), (-16, -55, -40, -7, -47, -24)), "#edffffff")
    p.restore()


def bow_transform(p, pose):
    p.translate(
        197 * pose.torso + 43 * pose.yaw, 651 + max(0.0, pose.pitch) * 41 + 3 * pose.breath - 104 * pose.recline
    )
    p.rotate(0.67 * pose.roll - 4.1 * pose.torso + 0.31 * pose.leaves)


def leaf(p, pose, s, shadow=False):
    p.save()
    p.scale(s * (1.0 - 0.10 * s * pose.torso), 1)
    p.rotate(-pose.leaves)
    leaf_path = region(-6, -26, (43, -86, 144, -102, 222, -1), (166, 80, 67, 95, -6, 28))
    if shadow:
        patch(p, leaf_path, 1, 13, "#41814d58")
    else:
        paint(p, leaf_path, grad(72, -63, 124, 65, (0, "#60d4a0"), (0.47, "#36bd8c"), (1, "#26a786")))
        paint(p, region(-5, 25, (62, 66, 160, 41, 218, -4), (166, 77, 65, 95, -6, 28)), "#92218870")
        paint(p, region(27, -48, (65, -72, 113, -79, 145, -58), (129, -64, 68, -70, 27, -48)), "#b8aff4bb")
        paint(p, region(28, -8, (52, -23, 111, -19, 141, -1), (105, -9, 66, -11, 28, -8)), "#1a745d")
        # No center outline: the two halves grow from one knot.
        paint(p, curve(0, -30, (43, -86, 144, -102, 222, -1), (166, 80, 67, 95, 0, 32)), None, GREEN, 5.7)
    p.restore()


def nose_bubble(p, pose):
    if pose.bubble < 0.015:
        return
    p.save()
    p.setOpacity(smooth(pose.bubble / 0.42))
    scale = (0.92 + 0.23 * pose.recline) * pose.bubble
    p.translate(21, 25 - 31 * pose.recline)
    p.rotate(-4 + 5 * cos(1.55 * pose.time) - 37 * pose.recline)
    p.scale(scale, scale)
    shape = region(
        0, 0, (71, -30, 112, -151, 193, -140), (254, -134, 281, -74, 252, -22), (205, 60, 109, 39, 0, 0)
    )
    paint(
        p,
        shape,
        grad(60, -144, 191, 37, (0, "#acd7feff"), (0.7, "#b499e1e9"), (1, "#d08bd0d8")),
        "#ad61aaba",
        4.1,
    )
    paint(
        p,
        region(
            144,
            -118,
            (179, -139, 219, -127, 233, -102),
            (242, -89, 227, -79, 218, -91),
            (204, -107, 183, -120, 144, -118),
        ),
        "#cffffffe",
    )
    oval(p, 238, -67, 7.8, 9.8, "#ceffffff")
    paint(p, region(179, 20, (217, 8, 232, -5, 245, -29), (242, -3, 212, 18, 179, 20)), "#70faffff")
    p.restore()


def dew(p, pose):
    if pose.recline < 0.45:
        return
    p.save()
    p.setOpacity(smooth((pose.recline - 0.45) / 0.44))
    p.translate(-66, 56)
    p.rotate(-pose.roll - pose.bank)
    p.scale(1.0, 0.95 + 0.16 * pose.breath)
    drop = region(0, 0, (1, 32, 14, 62, 9, 72), (5, 82, -10, 78, -10, 69), (-11, 57, -4, 39, 0, 0))
    paint(p, drop, grad(0, 0, 2, 79, (0, "#afffffff"), (1, "#af82dded")), "#9179c5ce", 2.9)
    oval(p, -5, 65, 2.4, 5.5, "#e1ffffff")
    p.restore()


def sparkles(p, pose):
    if pose.glint < 0.01:
        return
    p.save()
    p.setOpacity(pose.glint)
    for x, y, r in ((404, 89, 40), (510, 193, 24), (-795, 111, 32)):
        p.save()
        p.translate(x, y + 18 * sin(5 * pose.time + x))
        p.rotate(7 * sin(5 * pose.time + y))
        radius = r * (0.84 + 0.18 * sin(7 * pose.time + y))
        p.scale(radius, radius)
        mark = region(
            0,
            -1.25,
            (0.15, -0.23, 0.36, -0.17, 1, 0),
            (0.31, 0.16, 0.13, 0.28, 0, 1.25),
            (-0.15, 0.32, -0.22, 0.17, -1, 0),
            (-0.28, -0.2, -0.14, -0.3, 0, -1.25),
        )
        paint(p, mark, "#ffbd46", "#fffad5", 0.14)
        p.restore()
    p.restore()


def heart(p, pose):
    if pose.affection < 0.05:
        return
    p.save()
    p.setOpacity(pose.affection)
    p.translate(336, 30 + 100 * (1.0 - pose.affection) + 11 * cos(4.0 * pose.time))
    p.rotate(17 + 5 * sin(3.0 * pose.time))
    size = (0.62 + 0.38 * pose.affection) * (1.0 + 0.055 * sin(8.0 * pose.time))
    p.scale(size, size)
    shape = region(
        0,
        -25,
        (-25, -64, -75, -40, -60, -1),
        (-52, 21, -22, 43, 0, 60),
        (19, 47, 52, 23, 60, -1),
        (75, -41, 27, -62, 0, -25),
    )
    paint(p, shape, grad(0, -47, 0, 61, (0, "#ffacaa"), (1, "#ed5a64")), "#fff8ed", 7.0)
    oval(p, -34, -17, 7.0, 10.0, "#fff5ee")
    p.restore()


def question(p, pose):
    if pose.worry < 0.01:
        return
    p.save()
    p.setOpacity(pose.worry)
    p.translate(-442, 121 + 11 * cos(pose.time * 1.9))
    p.rotate(-14 + 4.2 * sin(2.0 * pose.time))
    q = curve(-38, -18, (-32, -84, 51, -69, 42, -14), (40, 5, 0, 8, 0, 30))
    for c, w in (("#fff9f3", 43), ("#ba652e", 27)):
        paint(p, q, None, c, w)
        oval(p, 0, 72, 0.55 * w, 0.55 * w, c)
    p.restore()


def draw(p: QPainter, bounds: QRectF, pose: Pose, *, shadow=True, layer=None):
    """Project joints to one view. 'layer' records the same geometry for art export."""

    def emit(name, draw_fn, *args):
        if layer is None or layer == name:
            draw_fn(p, pose, *args)

    p.save()
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    p.translate(bounds.center())
    # The desktop and the hero use a fixed stage with transparent side margins.
    # Compact uses (a square icon or portrait export) can crop those margins.
    margin = smooth(max(pose.left, pose.right) / 0.84)
    unit = min(bounds.width() / mix(1080.0, WIDTH, margin), bounds.height() / HEIGHT)
    p.scale(unit, unit)
    p.translate(0, BASE - HEIGHT / 2 - GROUND)
    if shadow:
        emit("contact", ground)
    emit("tail", tail)
    p.save()
    p.translate(0, GROUND - pose.hop)
    p.rotate(pose.bank)
    p.scale(1.0 + 0.32 * pose.settle - 0.004 * pose.breath, 1.0 + 0.012 * pose.breath - pose.settle)
    p.translate(0, -GROUND)
    emit("body", body)
    emit("belly", belly)
    transform = p.worldTransform()
    p.restore()
    emit("footL", feet, -1)
    emit("footR", feet, 1)
    p.setWorldTransform(transform)
    emit("wingL", wing, -1)
    emit("wingR", wing, 1)
    p.save()
    face_transform(p, pose)
    emit("face", disk)
    for s, tag in ((-1, "L"), (1, "R")):
        emit("blush" + tag, freckles, s)
        emit("eye" + tag, eye, s)
        emit("lid" + tag, lid, s)
    p.save()
    p.translate(pose.yaw * 9, 9 + pose.pitch * 6)
    p.scale(1.096 - 0.065 * abs(pose.yaw), 1.070 - 0.07 * pose.gape)
    emit("mouth", mouth)
    emit("lowerBill", lower_bill)
    emit("upperBill", upper_bill)
    emit("breathBubble", nose_bubble)
    emit("dew", dew)
    p.restore()
    p.restore()
    p.save()
    bow_transform(p, pose)
    emit("bowShadow", leaf, -1, True)
    emit("bowShadow", leaf, 1, True)
    emit("leafL", leaf, -1)
    emit("leafR", leaf, 1)
    p.restore()
    emit("sparkles", sparkles)
    emit("heart", heart)
    emit("question", question)
    p.restore()
