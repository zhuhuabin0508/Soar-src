"""NVD 定时聚合：计算查询窗口——UTC 当前时间往前 3 小时到 now（NVD lastModStartDate/lastModEndDate 用）。

注意：
- 沙箱里 datetime.strftime 会因受限 __builtins__ 抛 KeyError，改用属性拼接 + % 格式化；
- 沙箱 exec 采用 globals/locals 分离模式，模块级辅助函数对 main 不可见，辅助逻辑须写在 main 内。
"""


def main() -> dict:
    def fmt(t):
        return "%04d-%02d-%02dT%02d:%02d:%02d.000" % (
            t.year, t.month, t.day, t.hour, t.minute, t.second,
        )

    now = datetime.datetime.now(datetime.timezone.utc)
    start = now - datetime.timedelta(hours=3)
    return {"start": fmt(start), "end": fmt(now)}
