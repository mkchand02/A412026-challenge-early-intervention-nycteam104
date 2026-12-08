"""Live check against BigQuery: runs every tool's query and compares with the expected NY numbers.

Run in Cloud Shell after `bash scripts/load.sh NY` and CREATE PROPERTY GRAPH (notebook Section 13):

    cd agent
    export GOOGLE_CLOUD_PROJECT=<your-project>
    python -m ny_ei_agent.smoke

Each step prints PASS / FAIL / ERROR. On ERROR it prints the GQL so you can paste it into the
BigQuery console and fix the syntax there.
"""

from __future__ import annotations

import os
import sys
import traceback

os.environ.setdefault("EI_BACKEND", "bigquery")

from . import analysis  # noqa: E402
from .data import get_data  # noqa: E402

EXPECTED = {
    "traps": {"chains": 44, "chains_3plus_hops": 35, "breached_over_45d": 26},
    "breached_total": 26,
    "top_coordinator": ("SYN-PROV-NY-012", 7, 194),
    "fix_012": (7, 0, 19),
    "route_001": (["SYN-PROV-NY-001", "SYN-PROV-NY-009", "SYN-PROV-NY-017", "SYN-PROV-NY-027"], 35.8),
}


def main() -> int:
    d = get_data()
    print(f"backend={d.name} project={getattr(d, 'ds', '?')}\n")
    results = []

    def step(name, fn, check):
        try:
            got = fn()
            ok = check(got)
            results.append(ok)
            print(f"{'PASS' if ok else 'FAIL'}  {name}: {got if not ok else 'ok'}")
        except Exception as e:  # noqa: BLE001
            results.append(False)
            print(f"ERROR {name}: {type(e).__name__}: {e}")
            q = d.last_queries("gql", 1) if hasattr(d, "last_queries") else []
            if q:
                print("----- last GQL -----\n" + q[0] + "\n--------------------")
            traceback.print_exc(limit=1)

    step("correlated -{2,4}-> paths (GQL)", lambda: len(d.correlated_paths()), lambda n: n == 52)
    step("uncorrelated path count (GQL trap demo)", d.uncorrelated_path_count, lambda n: n > 1000)
    step("validate_data_traps", lambda: analysis.validate_data_traps(d)["summary"], lambda s: s == EXPECTED["traps"])
    step("trace_breached_chains", lambda: analysis.breached_chains(d)["breached_chains_total"], lambda n: n == 26)
    step("trace_chain_path CHAIN-NY-004 (GQL)", lambda: analysis.chain_path(d, "CHAIN-NY-004")["chain_days"], lambda n: n == 72)
    step(
        "rank_bounce_hubs",
        lambda: (lambda c: (c["coordinator_id"], c["breached"], c["child_days_over_limit"]))(
            analysis.bounce_hubs(d)["graph_view_coordinators"][0]
        ),
        lambda t: tuple(t) == EXPECTED["top_coordinator"],
    )
    step(
        "simulate_fix NY-012",
        lambda: (lambda r: (r["breached_before"], r["breached_after"], r["statewide_breached_after"]))(
            analysis.simulate_fix(d, "SYN-PROV-NY-012", "electronic_plus_precheck")
        ),
        lambda t: tuple(t) == EXPECTED["fix_012"],
    )
    step(
        "find_compliant_pathways demo child (GQL)",
        lambda: (lambda r: (r["recommended"]["route"], r["recommended"]["expected_days"]))(
            analysis.find_pathways(d, "SYN-PROV-NY-001", "36005019700", 22, True, True, False)
        ),
        lambda t: list(t[0]) == EXPECTED["route_001"][0] and t[1] == EXPECTED["route_001"][1],
    )
    step("equity_audit", lambda: len(analysis.equity_audit(d)["before"]), lambda n: n == 2)

    print(f"\n{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
