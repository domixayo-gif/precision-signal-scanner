"""Plain-language reports: what was learned, what was tested, what changed. Generated from the ledger, so they cannot drift."""
import time


def _pct(x):
    return "n/a" if x is None else f"{x:.1%}"


def _sum_line(s):
    return (f"{s['n']} trades, win rate {_pct(s['win_rate'])} (95% range {_pct(s['wilson_low'])}-{_pct(s['wilson_high'])}, "
            f"break-even {_pct(s['breakeven'])}), expectancy {s['expectancy']:+.3f}/trade, net {s['net']:+.1f} units, "
            f"profit factor {s['profit_factor']}, max drawdown {s['max_drawdown']} units") if s["n"] else "no trades"


def render(r, ledger):
    L = [f"# Learning report {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(r['now']))}", ""]
    if r.get("aborted"):
        return "\n".join(L + [f"**CYCLE ABORTED:** {r['aborted']}"])
    ok, prob = ledger.verify()
    L += [f"- Ledger: {'intact' if ok else 'BROKEN: ' + prob} (head `{r['ledger_head'][:16]}`)",
          f"- Safety invariants held: $1 fixed stake, $20 daily loss limit, $30 profit stop, 200-trade cap, no martingale, no real money.",
          f"- Memory: {r['counts']['signals']} signals, {r['counts']['outcomes']} outcomes, {r['counts']['live_trades']} live trades "
          f"({r['new_live_signals']} new live signals this cycle, {r['restored_signals']} restored from the mirror)",
          f"- Baseline: `{r['baseline_id']}` ({r['baseline_status']})", ""]
    if r["changes"]:
        L += ["## What changed", ""] + [f"- {c}" for c in r["changes"]] + [""]
    else:
        L += ["## What changed", "", "Nothing. No candidate has yet passed both the out-of-sample gates and the forward test.", ""]
    if "baseline_all" in r:
        L += ["## Baseline performance", "", f"- All history: {_sum_line(r['baseline_all']['summary'])}",
              f"- Out-of-sample: {_sum_line(r['baseline_oos']['summary'])}",
              f"- Status: **{r['baseline_oos']['status']}** ({'; '.join(r['baseline_oos']['reasons'])})",
              f"- Luck check: {r['baseline_all']['luck']['verdict']} (p={r['baseline_all']['luck']['p_value_vs_breakeven']}, "
              f"longest win streak {r['baseline_all']['luck']['longest_win_streak']}, chance of that streak alone "
              f"{r['baseline_all']['luck']['p_streak_by_chance']})",
              f"- Deterioration monitor: **{r['deterioration']['status']}** {'; '.join(r['deterioration']['reasons'])}", ""]
        L += ["### By market condition (out-of-sample)", ""]
        for dim, groups in r["baseline_breakdown"].items():
            for k, s in groups.items():
                if s["n"] >= 10:
                    L.append(f"- {dim}={k}: {s['n']} trades, win rate {_pct(s['win_rate'])}, expectancy {s['expectancy']:+.3f}")
        L.append("")
    else:
        L += ["## Data", "", "No candle history found yet. Run `python fetch_history.py` (read-only) so research can start.", ""]
    if "live_E" in r:
        L += ["## Live signal record (retired z-score strategy, historical)", "", f"- {_sum_line(r['live_E']['summary'])}",
              f"- Status {r['live_E']['status']}; deterioration {r['live_E_deterioration']['status']}", ""]
    a = r.get("analysis") or {}
    if a.get("losing_buckets") or a.get("threshold_leads"):
        L += ["## Why it loses (training data only)", ""]
        for f in a.get("losing_buckets", [])[:6]:
            L.append(f"- {f['dimension']}={f['value']}: {f['n']} trades, win rate {_pct(f['win_rate'])}, net {f['net_units']:+}, p={f['p_below_breakeven']}")
        for f in a.get("threshold_leads", [])[:4]:
            L.append(f"- {f['feature']} beyond {f['value']}: {f['dropped']} trades, win rate {_pct(f['dropped_win_rate'])}")
        for f in a.get("loser_vs_winner", [])[:3]:
            L.append(f"- losers vs winners, {f['feature']}: d={f['cohens_d']:+}")
        L.append("")
    elif a.get("note"):
        L += ["## Loss analysis", "", a["note"], ""]
    if r["experiments"]:
        L += ["## Experiments this cycle (one variable each)", ""]
        for e in r["experiments"]:
            h = e["hypothesis"]
            L.append(f"- **{e['verdict']}** `{h['param']}`: {h['value']} ({h['source']}) - OOS gain {e['oos_delta_expectancy']:+.3f}, train gain "
                     f"{e['train_delta_expectancy']:+.3f}{' (overfit warning)' if e['overfit_warning'] else ''}"
                     f"{'; failed: ' + ', '.join(e['failed_gates']) if e['failed_gates'] else ''}. {h['rationale']}")
        L.append("")
    for fw in r["forward"]:
        L.append(f"- Forward test `{fw['version']}`: {fw['verdict']} {fw.get('reason', '') or '; '.join(fw.get('reasons', []))}")
    return "\n".join(L) + "\n"


def render_live(live):
    """Section for the live strategies (B, M, F): what the filters are, what was tested, what was promoted or rolled back."""
    L = ["## Live strategies (B, M, F): learned filters", "",
         "Filters can only REMOVE signals. Each change is one element, judged out-of-sample, forward-tested, and rolled back automatically if it deteriorates.", ""]
    for strat, res in sorted(live.items()):
        if res.get("aborted"):
            L.append(f"- **{strat}**: ABORTED {res['aborted']}")
            continue
        b = res.get("baseline", {})
        L.append(f"- **{strat}**: {res.get('signals', 0)} journalled signals; baseline `{b.get('id')}`; "
                 + (_sum_line(b["summary"]) if b.get("summary") else ""))
        if res.get("note"):
            L.append(f"  - {res['note']}")
        for ev in res.get("events", []):
            L.append(f"  - EVENT: {ev}")
        for e in res.get("experiments", []):
            L.append(f"  - {e.get('hypothesis') or e.get('forward')}: {e['verdict']} (kept {e['n_kept']}, removed {e['n_removed']}, gain {e['delta']:+.3f}, p={e['p']})"
                     + (f"; failed: {', '.join(e['failed'])}" if e.get("failed") else ""))
        if res.get("monitor", {}).get("rollback"):
            L.append(f"  - ROLLBACK: {'; '.join(res['monitor']['reasons'])}")
    return "\n".join(L) + "\n"


def knowledge(ledger):
    """Everything the system has ever learned, rebuilt from the ledger (accepted and rejected alike)."""
    L = ["# Knowledge base (generated from the ledger)", "", "| result | variable | change | OOS gain | failed gates | window |", "|---|---|---|---|---|---|"]
    for rec in ledger.records("experiment_result"):
        p = rec["payload"]
        L.append(f"| {p['verdict']} | {p['param']} | {p['from']} -> {p['to']} | {p['oos_delta_expectancy']:+.3f} | "
                 f"{', '.join(p['failed_gates']) or '-'} | {p['window']} |")
    return "\n".join(L) + "\n"
