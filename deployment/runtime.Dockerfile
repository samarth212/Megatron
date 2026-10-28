FROM bug-bounty-langgraph:409ac92
COPY runtime/patch_budget.py /opt/megatron/patch_budget.py
RUN python /opt/megatron/patch_budget.py /app/packages/decepticon/decepticon/middleware/budget.py
COPY runtime/patch_roe.py /opt/megatron/patch_roe.py
COPY runtime/shared_limits.py /app/packages/decepticon/decepticon/middleware/shared_limits.py
RUN python /opt/megatron/patch_roe.py /app/packages/decepticon/decepticon/middleware/roe.py
COPY runtime/fixed_investigation.py /app/packages/decepticon/decepticon/middleware/fixed_investigation.py
COPY runtime/fixed_handoff.py /app/packages/decepticon/decepticon/middleware/fixed_handoff.py
COPY runtime/planning_progress.py /app/packages/decepticon/decepticon/middleware/planning_progress.py
COPY runtime/patch_investigation.py /opt/megatron/patch_investigation.py
RUN python /opt/megatron/patch_investigation.py /app/packages/decepticon/decepticon/agents/standard/decepticon.py
COPY runtime/coordination.py /app/packages/decepticon/decepticon/middleware/coordination.py
COPY runtime/patch_coordination.py /opt/megatron/patch_coordination.py
RUN python /opt/megatron/patch_coordination.py /app/packages/decepticon/decepticon
# The checkpoint volume is private to each job and shared by its workers.
ENV MEGATRON_LIMITS_DIR=/app/.langgraph_api/tool-limits
