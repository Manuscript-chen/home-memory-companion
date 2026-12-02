"""轨迹到事件。纯函数，不读数据库，不调用模型。

v2 语义（计划书第 8 章）：

- 同类两框都在内区，中心距离**超过**画面宽度的 0.20 才算“分得开”，各自续轨迹、
  各自判定；框叠在一起（中心距离不超过这个门槛）或两条框共用同一个轨迹编号
  （编号无法稳定分成两条）都算“分不开”，这些轨迹各发一次 `unseparated`，
  不挑选其中一件、不丢掉其他件，也不关闭轨迹。解除后可再按 placed/removed 判定。
- 不再写 `conflict`。`unseparated` 只是视觉动作，口述侧不接受。
- 所有事件都是 4 元组 `(cls, action, score, track_id)`，第 4 项是轨迹编号；
  检测没有带编号（最近邻备用路径）时为 `None`。
"""

import itertools
import math
from dataclasses import dataclass, field
from statistics import median

_SERIAL = itertools.count(1)

BORDER = 0.08
STILL = 0.05
MOVING = 0.15
PLACE_S = 2.6
LOST_S = 1.5
SPEED_WINDOW_S = 0.4
# 最近邻续轨、判断是否分得开共用这个门槛（计划书第 8 章：0.20 × 画面宽度）。
MATCH_DIST = 0.20


def in_inner(cx, cy, frame_w, frame_h):
    return (
        BORDER * frame_w <= cx <= (1 - BORDER) * frame_w
        and BORDER * frame_h <= cy <= (1 - BORDER) * frame_h
    )


def speeds(points, frame_w):
    values = []
    for a, b in zip(points, points[1:]):
        dt = b[0] - a[0]
        if dt <= 1e-6:
            continue
        values.append(math.hypot(b[1] - a[1], b[2] - a[2]) / dt / frame_w)
    return values


def judge(points, now, frame_w, frame_h):
    """points 是 (t, cx, cy)。返回 placed、removed、occluded 或 unknown。"""
    if len(points) < 2:
        return "unknown"
    last_t, cx, cy = points[-1]
    gap = now - last_t
    recent = [p for p in points if p[0] >= last_t - SPEED_WINDOW_S]
    recent_speeds = speeds(recent, frame_w)
    speed = median(recent_speeds) if recent_speeds else 0.0
    inner = in_inner(cx, cy, frame_w, frame_h)

    if gap >= LOST_S:
        if (not inner) or speed >= MOVING:
            return "removed"
        if inner and speed < STILL:
            return "occluded"
        return "unknown"

    window = [p for p in points if p[0] >= now - PLACE_S]
    if not window or window[0][0] > now - PLACE_S + 0.25:
        return "unknown"
    if any(b[0] - a[0] > 0.6 for a, b in zip(window, window[1:])):
        return "unknown"
    if any(not in_inner(p[1], p[2], frame_w, frame_h) for p in window):
        return "unknown"
    window_speeds = speeds(window, frame_w)
    if not window_speeds:
        return "unknown"
    if median(window_speeds) >= STILL or any(item >= MOVING for item in window_speeds):
        return "unknown"
    return "placed"


def _parse_detection(item):
    if len(item) == 5:
        cls, cx, cy, score, track_id = item
        return cls, float(cx), float(cy), float(score), track_id
    cls, cx, cy, score = item
    return cls, float(cx), float(cy), float(score), None


def _inseparable_indices(parsed, frame_w, frame_h):
    """返回 {类别: {检测下标}}：这些同类框分不开，应记 unseparated。

    按类别分组后两两比较（不能只看前两个框而忽略第三个）：
      - 两条框的中心距离超过画面宽度的 0.20 → 分得开，各自成条；
      - 距离不超过这个门槛（框叠在一起），或两条框共用一个轨迹编号
        （编号无法稳定分成两条）→ 分不开。
    传递闭包：三个框里 1 与 2 分不开、2 与 3 分不开时，三条都先记下。
    """
    grouped = {}
    for index, item in enumerate(parsed):
        cls, cx, cy, _score, _track_id = item
        if in_inner(cx, cy, frame_w, frame_h):
            grouped.setdefault(cls, []).append(index)

    limit = MATCH_DIST * frame_w
    result = {}
    for cls, indices in grouped.items():
        if len(indices) < 2:
            continue
        parent = {index: index for index in indices}

        def find(index):
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def union(left, right):
            left_root, right_root = find(left), find(right)
            if left_root != right_root:
                parent[right_root] = left_root

        for pos, left in enumerate(indices):
            for right in indices[pos + 1:]:
                left_cls, left_x, left_y, _ls, left_id = parsed[left]
                right_cls, right_x, right_y, _rs, right_id = parsed[right]
                distance = math.hypot(left_x - right_x, left_y - right_y)
                same_track = left_id is not None and left_id == right_id
                if same_track or distance <= limit:
                    union(left, right)

        members = {}
        for index in indices:
            members.setdefault(find(index), []).append(index)
        bad = set()
        for group in members.values():
            if len(group) >= 2:
                bad.update(group)
        if bad:
            result[cls] = bad
    return result


def find_conflict(detections, frame_w, frame_h):
    """兼容旧名：返回分不开的每一件 `(cls, score, track_id)`；没有则空列表。

    旧版把“两个同类框相距很远”叫 conflict 并两边都不写；v2 已改成：
    分得开各自成条，分不开的才在这里返回，调用方写 `unseparated`。
    """
    parsed = [_parse_detection(item) for item in detections]
    bad = _inseparable_indices(parsed, frame_w, frame_h)
    found = []
    for cls, indices in bad.items():
        for index in sorted(indices):
            item = parsed[index]
            found.append((item[0], item[3], item[4]))
    return found


def category_velocity_fallback(tracks, target_track, now, frame_w):
    """节点 E 类别级速度兜底（纯函数，不写库）。

    触发条件（计划书第 7 章 / 回归表 L-23-fallback）：
    1. 仅在 target_track 的轨迹编号已经断开（已无连续更新，gap >= LOST_S）时检查；
       编号连续时绝不触发；
    2. 同一类别存在另一条轨迹（不同 track_id 或不同 serial），在 target_track
       最后一次出现附近或之后持续移动，且按画宽归一后的速度 >= MOVING（0.15）。

    满足时返回触发兜底的同类移动轨迹（用于记为 removed），否则返回 None。
    """
    if target_track is None or not target_track.points:
        return None
    last_t = target_track.points[-1][0]
    if now - last_t < LOST_S:
        # 编号仍然连续（未超丢失容忍），兜底不得触发。
        return None
    for other in tracks:
        if other is target_track or other.cls != target_track.cls:
            continue
        if (
            target_track.track_id is not None
            and other.track_id is not None
            and other.track_id == target_track.track_id
        ):
            continue
        if len(other.points) < 2:
            continue
        # 另一条同类轨迹须在原轨迹断轨窗口内或之后出现过移动
        relevant = [p for p in other.points if p[0] >= last_t - SPEED_WINDOW_S]
        if len(relevant) < 2:
            continue
        seg_speeds = speeds([(p[0], p[1], p[2]) for p in relevant], frame_w)
        if not seg_speeds:
            continue
        if max(seg_speeds) >= MOVING or median(seg_speeds) >= MOVING:
            return other
    return None


@dataclass
class Track:
    cls: str
    points: list = field(default_factory=list)
    last_action: str | None = None
    closed: bool = False
    track_id: int | None = None
    serial: int = 0


def update_tracks(tracks, detections, now, frame_w, frame_h, *, category_fallback=False):
    """detections 是 (cls, cx, cy, score)，或再加 track_id。

    没有 track_id 时用最近邻（同一帧一条轨迹只接一个框）。按编号续轨是
    ByteTrack 输出进入状态机的方式。返回新事件列表 `(cls, action, score, track_id)`。

    category_fallback=True 时启用节点 E 的类别级速度兜底：仅在编号已断开且
    同类另一条轨迹速度 >= 0.15 时将原轨迹判为 removed；编号连续时绝不触发。
    """
    parsed = [_parse_detection(item) for item in detections]
    bad = _inseparable_indices(parsed, frame_w, frame_h)
    bad_indices = set()
    for indices in bad.values():
        bad_indices.update(indices)

    events = []
    matched = set()
    involved = set()
    for index, (cls, cx, cy, score, track_id) in enumerate(parsed):
        best = None
        if track_id is not None:
            for track in tracks:
                if track.closed or track.cls != cls or track.track_id != track_id:
                    continue
                best = track
                break
        else:
            best_d = MATCH_DIST * frame_w
            for track in tracks:
                if track.closed or track.cls != cls or not track.points:
                    continue
                if track.track_id is not None or id(track) in matched:
                    continue
                if now - track.points[-1][0] > LOST_S:
                    continue
                distance = math.hypot(track.points[-1][1] - cx, track.points[-1][2] - cy)
                if distance < best_d:
                    best, best_d = track, distance
        if best is None:
            best = Track(cls=cls, points=[], track_id=track_id, serial=next(_SERIAL))
            tracks.append(best)
        best.points.append((now, cx, cy, score))
        matched.add(id(best))
        if index in bad_indices:
            involved.add(id(best))

    fallback_consumed = set()
    for track in tracks:
        if track.closed:
            continue
        if id(track) in fallback_consumed:
            continue
        # ByteTrack 编号；备用最近邻路径没有编号时用负数临时编号，只为实例分记稳定。
        emitted_id = track.track_id if track.track_id is not None else -track.serial
        sample = [point[3] for point in track.points[-5:]]
        if id(track) in involved:
            # 分不开：每条涉及轨迹各发一次，不关闭轨迹，也不挑选其中一件。
            if track.last_action != "unseparated":
                track.last_action = "unseparated"
                events.append((track.cls, "unseparated", median(sample), emitted_id))
            continue
        # 分得开（或已解除）：恢复 placed/removed/occluded 判定。
        if track.last_action == "unseparated":
            track.last_action = None
        action = judge([(p[0], p[1], p[2]) for p in track.points], now, frame_w, frame_h)
        if (
            category_fallback
            and action in {"occluded", "unknown"}
            and track.last_action == "placed"
            and id(track) not in matched
        ):
            mover = category_velocity_fallback(tracks, track, now, frame_w)
            if mover is not None:
                action = "removed"
                # 若接替移动的断号碎片从未独立 placed，则将其关闭以免重复再报一次 removed
                if mover.last_action is None:
                    mover.closed = True
                    fallback_consumed.add(id(mover))
        if action == "unknown" or action == track.last_action:
            continue
        track.last_action = action
        if action in {"removed", "occluded"}:
            track.closed = True
        events.append((track.cls, action, median(sample), emitted_id))
    return events