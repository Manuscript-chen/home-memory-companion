"""实例编号分配：同一物品编号（object_id）下用 instance_id 区分第几件。

依据计划书第 8 章与附录 C：同一物品多件时用分记区分，字段名是
`instance_id`，事件行与当前状态表使用同一个编号。跟踪只连接框、给出编号，
这里把跟踪编号稳定映射成 1..n，不另外做外观识别。

约定：
- 键是 `(cls, track_id)`；同一键重复查询得到同一个编号。
- 每个类别从 1 起分配（“同类从 1 起”）。
- `release` 只解除映射，编号不在本次进程内复用：避免新轨迹顶替旧分记，
  让已经写进事件和证据文件名的 instance_id 指向另一件东西。
"""

from __future__ import annotations


class InstanceMap:
    """按 (cls, track_id) 稳定分配 1..n。"""

    def __init__(self):
        self._instances = {}
        self._next = {}

    def get(self, cls, track_id) -> int:
        key = (cls, track_id)
        if key in self._instances:
            return self._instances[key]
        self._next[cls] = self._next.get(cls, 0) + 1
        self._instances[key] = self._next[cls]
        return self._instances[key]

    def release(self, cls, track_id) -> None:
        self._instances.pop((cls, track_id), None)

    def __len__(self):
        return len(self._instances)

    def snapshot(self) -> dict:
        """只读快照，便于日志和测试。"""
        return dict(self._instances)