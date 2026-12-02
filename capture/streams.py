"""双码流窗口和断线等待。这里不打开网络。

计划书第 8 章：子码流负责门控（发现动了没有），主码流负责判定（数像素、
判 placed/removed）。两路不是同一条回路，所以时间由节点 B 的循环开始时刻
（`started`）算，不读主码流画面自己的时间戳。

- `TAIL_S = 3.0`：子码流说“不动了”之后再读 3.0 秒主码流，长于 `LOST_S 1.5`，
  保证静置判定和“消失”判定都拿得到足够的帧。
- `MIN_WINDOW_S = 4.0`：一次主码流窗口至少从第一帧成功读到主码流的时刻
  `first_main` 起再开 4.0 秒。还没有读到第一帧时，门控已变假则只按尾巴关窗，
  不会一直开着。
- `COOLDOWN_S = 2.0`：窗口关掉后 2.0 秒内不再重开，短于 3.0 秒尾巴，下一次
  真正有动静还能很快进来，但不会一个动作开两次窗。
"""

TAIL_S = 3.0
MIN_WINDOW_S = 4.0
COOLDOWN_S = 2.0


def next_delay(delay, cap=30.0):
    """读失败后的下一次等待。第一次等待由调用方从 1 秒开始。"""
    return min(float(delay) * 2.0, float(cap))


def backoff_sequence(times, cap=30.0):
    delay = 1.0
    values = []
    for _ in range(times):
        values.append(delay)
        delay = next_delay(delay, cap)
    return values


class MainWindow:
    """触发为真时读主码流；变为假之后再读 tail_s 秒，然后关掉。

    窗口至少再保持 `min_s` 秒，从本段窗口内第一帧成功读到主码流的时刻
    `first_main` 起算；关掉后 `cooldown_s` 秒内不重开。
    """

    def __init__(self, tail_s=TAIL_S, min_s=MIN_WINDOW_S, cooldown_s=COOLDOWN_S):
        self.tail_s = float(tail_s)
        self.min_s = float(min_s)
        self.cooldown_s = float(cooldown_s)
        self.open = False
        self.opened_at = None
        self.first_main = None
        self.tail_until = None
        self.closed_at = None
        self.reads = 0
        self.last_now = 0.0

    def shut(self):
        """主动关窗（例如画面冻结、要换一路流）。关闭时刻用于冷却判断。"""
        if self.open:
            self.closed_at = self.last_now
        self.open = False
        self.tail_until = None
        self.first_main = None

    def note_first_main(self, started):
        """记下本段窗口内第一帧成功读到主码流的时刻，用循环开头的 started。"""
        if self.open and self.first_main is None:
            self.first_main = float(started)

    def step(self, now, trigger_on):
        """返回 (是否读取主码流, 是否刚打开窗口)。"""
        self.last_now = float(now)
        if trigger_on:
            if not self.open:
                if self.closed_at is not None and now < self.closed_at + self.cooldown_s:
                    return False, False
                self.open = True
                self.opened_at = float(now)
                self.first_main = None
                self.tail_until = None
                self.reads += 1
                return True, True
            self.tail_until = None
            self.reads += 1
            return True, False
        if not self.open:
            return False, False
        if self.tail_until is None:
            self.tail_until = now + self.tail_s
        if self.first_main is None:
            end = self.tail_until
        else:
            end = max(self.tail_until, self.first_main + self.min_s)
        if now <= end + 1e-9:
            self.reads += 1
            return True, False
        self.shut()
        return False, False
