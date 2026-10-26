FROM bug-bounty-langgraph:409ac92
COPY runtime/patch_budget.py /opt/megatron/patch_budget.py
RUN python /opt/megatron/patch_budget.py /app/packages/decepticon/decepticon/middleware/budget.py
