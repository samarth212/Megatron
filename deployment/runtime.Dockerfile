FROM bug-bounty-langgraph:409ac92
COPY runtime/patch_budget.py /opt/megatron/patch_budget.py
RUN python /opt/megatron/patch_budget.py /app/packages/decepticon/decepticon/middleware/budget.py
COPY runtime/patch_roe.py /opt/megatron/patch_roe.py
COPY runtime/shared_limits.py /app/packages/decepticon/decepticon/middleware/shared_limits.py
RUN python /opt/megatron/patch_roe.py /app/packages/decepticon/decepticon/middleware/roe.py
# The checkpoint volume is private to each job and shared by its workers.
ENV MEGATRON_LIMITS_DIR=/app/.langgraph_api/tool-limits
