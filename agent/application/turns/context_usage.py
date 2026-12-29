# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from collections.abc import Callable

from agent.application.views.context_usage import ContextUsageView
from agent.protocol.context_usage import ContextUsageRecord


class ContextUsageProjection:
    """持有单个活动会话的用量投影，由根会话所有者驱动并负责持久化。

    订阅属于根会话展示生命周期，调用方负责解除；不创建任务或读取外部数据。
    """

    def __init__(self) -> None:
        """初始化尚未执行模型调用的新会话展示。"""
        self._identity: tuple[str, str] | None = None
        self._record: ContextUsageRecord | None = None
        self._view = ContextUsageView("initial")
        self._listeners: list[Callable[[ContextUsageView], None]] = []

    @property
    def view(self) -> ContextUsageView:
        """返回当前可见快照。"""
        return self._view

    @property
    def committed(self) -> ContextUsageRecord | None:
        """返回已确认的会话用量，退出和恢复不采用进行中的预览。"""
        return self._record

    def preview(self, record: ContextUsageRecord | None) -> None:
        """展示本轮最近快照或撤回预览，均不推进已提交序号。"""
        if record is None:
            self._publish_record(self._record)
        elif self.accepts(record):
            self._publish_record(record)

    def subscribe(self, listener: Callable[[ContextUsageView], None]) -> Callable[[], None]:
        """立即交付当前值并返回幂等的取消订阅函数。"""
        self._listeners.append(listener)
        try:
            listener(self._view)
        except BaseException:
            self._listeners.remove(listener)
            raise

        def unsubscribe() -> None:
            """移除本次订阅，不影响其他展示端。"""
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def activate(
        self, cid: str, sid: str, *, initial: bool, record: ContextUsageRecord | None = None,
    ) -> None:
        """按当前会话一次发布本地快照，防止跨会话展示。"""
        if record is not None and (initial or (record.cid, record.sid) != (cid, sid)):
            raise ValueError("context usage does not match the resumed session")
        self._identity = (cid, sid)
        self._record = record
        if initial:
            self._publish(ContextUsageView("initial"))
        else:
            self._publish_record(record)

    def accepts(self, record: ContextUsageRecord) -> bool:
        """仅接收活动会话中比已保存事实更新的事件序号。"""
        return (
            self._identity == (record.cid, record.sid)
            and (self._record is None or record.event_seq > self._record.event_seq)
        )

    def mark_started(self) -> None:
        """首个模型请求开始后，不把缺失用量继续展示为新会话。"""
        if self._view.status == "initial":
            self._publish(ContextUsageView("unknown"))

    def apply(self, record: ContextUsageRecord) -> bool:
        """替换最近和累计快照；不从本地事件累加计费。"""
        if not self.accepts(record):
            return False
        self._record = record
        self._publish_record(record)
        return True

    def close(self, *, clear_listeners: bool = False) -> None:
        """释放活动会话事实，根展示结束时一并释放订阅。"""
        self._identity = None
        self._record = None
        self._publish(ContextUsageView("unknown"))
        if clear_listeners:
            self._listeners.clear()

    def _publish_record(self, record: ContextUsageRecord | None) -> None:
        """根据可靠计数的可用性形成展示状态。"""
        known = record is not None and (
            (record.model_context_window is not None and record.last_total_tokens is not None)
            or (
                record.model_context_window is None
                and record.total_token_usage is not None
                and record.total_token_usage.is_complete
            )
        )
        self._publish(ContextUsageView("known" if known else "unknown", record))

    def _publish(self, view: ContextUsageView) -> None:
        """仅在快照变化时通知当前订阅者。"""
        if view == self._view:
            return
        self._view = view
        for listener in tuple(self._listeners):
            listener(view)


if __name__ == '__main__':
    pass
