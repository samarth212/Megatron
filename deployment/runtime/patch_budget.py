"""Apply reviewed fixes to the exact pinned Decepticon budget module."""
import hashlib
from pathlib import Path
import sys


def patch(path):
    source = path.read_text()
    expected = '5550558a505b33345b7745b5ef3583a3880d791eafbeeeee328e363658110b98'
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise RuntimeError('budget source differs from reviewed upstream; refusing to patch')
    source = source.replace('import logging\n', 'import logging\nimport math\n')
    source = source.replace('class BudgetExceeded(RuntimeError):', '''class BudgetAccountingUnavailable(RuntimeError):
    """A configured budget cannot establish a trustworthy current spend."""


class BudgetExceeded(RuntimeError):''')
    start = source.index('                except Exception as exc:', source.index('    def _check_one('))
    end = source.index('                self._cache.set(scope_key, cached)', start)
    source = source[:start] + '''                except Exception as exc:
                    raise BudgetAccountingUnavailable(
                        f"Spend lookup failed for {scope_key}; model call blocked"
                    ) from exc
                if not math.isfinite(cached) or cached < 0:
                    raise BudgetAccountingUnavailable(
                        f"Invalid spend for {scope_key}; model call blocked"
                    )
''' + source[end:]
    # Always query before a budget-controlled call: stale cached values cannot
    # detect an accounting outage. Keep the cache interface for compatibility.
    source = source.replace('cached = self._cache.get(scope_key)', 'cached = None')
    source = source.replace('''    Returns 0.0 on any failure — the middleware treats provider exceptions
    as "no data this turn, don't enforce" rather than as a hard error,
    so a transient proxy blip can't terminate an active engagement. A
    scope tag with no recorded spend also yields 0.0.''', '''    Fail closed on configuration, transport, HTTP, and response errors.
    A valid response with no matching tag means no recorded spend.''')
    source = source.replace('''        return 0.0
    try:
        import httpx''', '''        raise BudgetAccountingUnavailable("Cannot resolve accounting configuration") from exc
    try:
        import httpx''')
    start = source.index('        for row in resp.json():')
    source = source[:start] + '''        rows = resp.json()
        if not isinstance(rows, list):
            raise ValueError("spend response must be a list")
        result = 0.0
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("individual_request_tag"), str):
                raise ValueError("invalid spend row")
            raw = row.get("total_spend")
            if raw is None or isinstance(raw, bool):
                raise ValueError("missing or invalid spend")
            spent = float(raw)
            if not math.isfinite(spent) or spent < 0:
                raise ValueError("invalid spend")
            if row["individual_request_tag"] == scope_key:
                result += spent
        return result
    except Exception as exc:
        raise BudgetAccountingUnavailable("LiteLLM accounting unavailable; model call blocked") from exc
'''
    # Update the overview to describe the actual patched behavior.
    source = source.replace('lazily before each model call and cache for the poll interval so we\ndon\'t hammer the proxy on tight inference loops.', 'before every budget-controlled model call. Accounting errors block the call.')
    path.write_text(source)


if __name__ == '__main__':
    patch(Path(sys.argv[1]))
