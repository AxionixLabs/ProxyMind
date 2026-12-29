from agent.application.approvals.models import normalize_approval_decision
from agent.application.views import ApprovalView


def build_approval_view(approval, *, decision, source="user"):
    """为终端渲染用例构造已经完成的审批结果。"""
    if source == "auto_review":
        raise ValueError("automatic review must use ApprovalReviewView")
    value = normalize_approval_decision(decision)
    state = {"cancel": "cancelled", "decline": "denied"}.get(value, "approved")
    return ApprovalView(approval=dict(approval), decision=value, state=state, source=source)
