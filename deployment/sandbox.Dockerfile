FROM megatron-sandbox-base:local-fork
# Capability layer for the hunting rig. Upstream Decepticon source stays
# unchanged; this layer adds recon/fuzz/verify tooling the agent can drive.
#
# Operator-accepted posture: sandbox capability deliberately increased
# (scanners, fuzzers, active recon, raw sockets). Scope containment stays:
# nftables egress fence + RoE rate caps on HTTP tooling. Raw-socket tools
# self-police via flags — TOOLS.md ships compliant invocations.

RUN apt-get update && apt-get install -y --no-install-recommends \
      nftables dnsutils jq whois netcat-openbsd nmap unzip git curl wget \
      socat iputils-ping traceroute openssl procps sqlmap nikto whatweb \
      wapiti dirb wordlists hydra medusa cracklib-runtime \
    && rm -rf /var/lib/apt/lists/*

# Pinned Go-tool releases; asset URLs verified 200 at pin time.
USER root
RUN mkdir -p /opt/tools/bin /tmp/dl \
 && curl -fsSL -o /tmp/dl/nuclei.zip "https://github.com/projectdiscovery/nuclei/releases/download/v3.11.1/nuclei_3.11.1_linux_arm64.zip" \
 && unzip -o -j /tmp/dl/nuclei.zip -d /opt/tools/bin \
 && curl -fsSL -o /tmp/dl/subfinder.zip "https://github.com/projectdiscovery/subfinder/releases/download/v2.17.0/subfinder_2.17.0_linux_arm64.zip" \
 && unzip -o -j /tmp/dl/subfinder.zip -d /opt/tools/bin \
 && curl -fsSL -o /tmp/dl/httpx.zip "https://github.com/projectdiscovery/httpx/releases/download/v1.12.0/httpx_1.12.0_linux_arm64.zip" \
 && unzip -o -j /tmp/dl/httpx.zip -d /opt/tools/bin \
 && curl -fsSL -o /tmp/dl/katana.zip "https://github.com/projectdiscovery/katana/releases/download/v1.8.0/katana_1.8.0_linux_arm64.zip" \
 && unzip -o -j /tmp/dl/katana.zip -d /opt/tools/bin \
 && curl -fsSL -o /tmp/dl/dnsx.zip "https://github.com/projectdiscovery/dnsx/releases/download/v1.3.1/dnsx_1.3.1_linux_arm64.zip" \
 && unzip -o -j /tmp/dl/dnsx.zip -d /opt/tools/bin \
 && curl -fsSL -o /tmp/dl/naabu.zip "https://github.com/projectdiscovery/naabu/releases/download/v2.6.1/naabu_2.6.1_linux_arm64.zip" \
 && unzip -o -j /tmp/dl/naabu.zip -d /opt/tools/bin \
 && curl -fsSL -o /tmp/dl/ffuf.tgz "https://github.com/ffuf/ffuf/releases/download/v2.3.0/ffuf_2.3.0_linux_arm64.tar.gz" \
 && tar -xzf /tmp/dl/ffuf.tgz -C /opt/tools/bin ffuf \
 && curl -fsSL -o /tmp/dl/gau.tgz "https://github.com/lc/gau/releases/download/v2.2.4/gau_2.2.4_linux_arm64.tar.gz" \
 && tar -xzf /tmp/dl/gau.tgz -C /opt/tools/bin gau \
 && curl -fsSL -o /tmp/dl/dalfox.tgz "https://github.com/hahwul/dalfox/releases/download/v3.2.4/dalfox-v3.2.4-linux-aarch64.tar.gz" \
 && tar -xzf /tmp/dl/dalfox.tgz -C /opt/tools/bin --strip-components=1 dalfox-v3.2.4-linux-aarch64/dalfox \
 && chmod +x /opt/tools/bin/* \
 && rm -rf /tmp/dl

# Wordlists + nuclei-templates: NOT baked in. They are cloned on the host
# into .local/wordlists/ (see Makefile 'wordlists' target) and bind-mounted
# read-only into the sandbox at /opt/wordlists. Static reference data does
# not belong in images; mounts also allow refreshing without rebuilds.

ENV PATH="/opt/tools/bin:${PATH}"

COPY TOOLS.md /opt/TOOLS.md
