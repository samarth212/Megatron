FROM megatron-decepticon-base:local-fork
# Agent logic and runtime guards are native source in ../Decepticon.
# No copied middleware or source-rewriting patches belong in this layer.
ENV DECEPTICON_MEGATRON_RUNTIME=1 \
    MEGATRON_LIMITS_DIR=/app/.langgraph_api/tool-limits
