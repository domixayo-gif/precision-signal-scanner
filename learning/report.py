"""Plain-language reports: what was learned, what was tested, what changed. Generated from the ledger, so they cannot drift."""
import time

from learning.safety import INVARIANTS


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
          f"- Safety invariants held: ${INVARIANTS['stake']:.2f} fixed stake, -${INVARIANTS['batch_loss_limit']:.0f} batch loss limit, +${INVARIANTS['batch_profit_target']:.0f} batch target, {INVARIANTS['batch_max_trades']}-trade cap, PRACTICE-only, no martingale, no real money.",
          f"- Memory: {r['counts']['signals']} signals, {r['counts']['outcomes']} outcomes, {r['counts']['live_trades']} live trades "
          f"({r['new_live_signals']} new live signals this cycle, {r['restored_signals']} restored from the mirror)",
          f"- Research baseline: `{r['baseline_id']}` ({r['baseline_status']}); separate Z-score research family, NOT the deployed B/M/E/F scanner strategy.", ""]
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
    if "broker_confirmed" in r:
        L += ["## Journal-recorded broker-confirmed PRACTICE results (separate from replay/shadow)", ""]
        for strategy, summary in r["broker_confirmed"].items():
            if summary["n"]:
                L.append(f"- Strategy {strategy}: {summary['n']} settled trades; {summary['wins']} wins, {summary['losses']} losses, {summary['draws']} draws; recorded net {summary['net']}; known net values {summary['net_known']}/{summary['n']}.")
        L.append("")
    if "production_replay" in r:
        pr = r["production_replay"]
        L += ["## Production strategy historical replay (NOT broker-confirmed)", "",
              "These results replay the production B/M/E/F entry functions on the supplied historical candles. They are research evidence only, not executed PRACTICE results or proof of profitability.",
              f"- Payout assumption: {pr['payout_assumption']}; entry approximation: {pr['entry_model']}.",
              f"- Valid assets: {len(pr['valid_assets'])}; rejected assets due to data quality: {len(pr['rejected_assets'])}.",
              "- OTC and regular instruments are reported separately; exposure limits are applied per strategy and expiry.", ""]
        for strategy, block in pr["strategies"].items():
            L.append(f"### Strategy {strategy}: {block['signals_generated']} raw signals, {block['observations_after_exposure']} observations after exposure")
            for market, expiries in block["markets"].items():
                for expiry, summary in expiries.items():
                    L.append(f"- {market}, {expiry}m: {_sum_line(summary)}")
            L.append("")
        fair = pr.get("fair_comparison", {})
        if fair.get("markets"):
            L += ["## Fair production-strategy comparison (common instruments and dates)", "",
                  f"- Method: {fair.get('method')}. Final holdout p-values use {fair.get('multiple_testing_correction')} across {fair.get('tests_adjusted_for')} strategy/expiry/payout/market-class tests in this replay.",
                  "- Historical payout is not recorded in the candle source; holdout expectancy is stress-tested at 70%, 75%, 80%, 83%, 85%, and 90% payout assumptions. These are scenarios, not observed payouts.",
                  "- Boundary-crossing trades are purged; train, validation and final holdout results are reported separately. No strategy is promoted from this comparison.", ""]
            for market, block in fair["markets"].items():
                window = block["common_window"]
                L.append(f"### {market}: common window {time.strftime('%Y-%m-%d', time.gmtime(window['start_ts']))} to {time.strftime('%Y-%m-%d', time.gmtime(window['end_ts']))}; assets: {', '.join(window['assets'])}")
                for strategy, strategy_data in block["strategies"].items():
                    L.append(f"**Strategy {strategy}** ({strategy_data['signals_in_common_window']} signals)")
                    for expiry, split in strategy_data["expiries"].items():
                        hold = split["holdout_luck"]
                        coverage = split["coverage"]
                        L.append(f"- {expiry}m — train: {_sum_line(split['train'])}; validation: {_sum_line(split['validation'])}; holdout: {_sum_line(split['holdout'])}; adjusted holdout p={hold['p_value_adjusted']} (n={hold['n']}); active/no-trade days train {coverage['train']['active_trade_days']}/{coverage['train']['no_trade_days']}, validation {coverage['validation']['active_trade_days']}/{coverage['validation']['no_trade_days']}, holdout {coverage['holdout']['active_trade_days']}/{coverage['holdout']['no_trade_days']}; purged={split['purged_boundary_or_range']}.")
                        for split_name, regimes in split["by_regime"].items():
                            for regime, summary in regimes.items():
                                L.append(f"  - {split_name} regime={regime}: {_sum_line(summary)}")
                        for payout, scenario in split.get("payout_sensitivity", {}).items():
                            summary, luck = scenario["summary"], scenario["luck"]
                            L.append(f"  - Holdout payout {payout}: {_sum_line(summary)}; adjusted p={luck['p_value_adjusted']} (n={luck['n']}).")
                L.append("")
        if pr.get("diagnostics"):
            L += ["## Signal and no-trade diagnostics", "",
                  "Counts are per strategy and asset. A rejected opportunity is not counted as a trade; no-trade days remain visible in the fair comparison above.", ""]
            for strategy, assets in pr["diagnostics"].items():
                considered = sum(v.get("candles_considered", 0) for v in assets.values())
                emitted = sum(v.get("signals_emitted", 0) for v in assets.values())
                no_signal = sum(v.get("no_signal", 0) for v in assets.values())
                gaps = sum(v.get("non_contiguous_window", 0) + v.get("missing_next_candle", 0) for v in assets.values())
                reasons = {}
                for value in assets.values():
                    for reason, count in value.get("rejections", {}).items():
                        reasons[reason] = reasons.get(reason, 0) + count
                L.append(f"- Strategy {strategy}: {considered} candles considered; {emitted} signals emitted; {no_signal} strategy rejections; {gaps} gap-related skips.")
                for reason, count in sorted(reasons.items(), key=lambda item: -item[1])[:5]:
                    L.append(f"  - {reason}: {count}")
            L.append("")
        if pr["rejected_assets"]:
            L += ["Rejected market data:", ""] + [f"- {asset}: {reason}" for asset, reason in pr["rejected_assets"].items()] + [""]
    if "live_E" in r:
        L += ["## Strategy E journal shadow outcomes (2-minute expiry; not broker-confirmed)", "", f"- {_sum_line(r['live_E']['summary'])}",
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


def knowledge(ledger):
    """Everything the system has ever learned, rebuilt from the ledger (accepted and rejected alike)."""
    L = ["# Knowledge base (generated from the ledger)", "", "| result | variable | change | OOS gain | failed gates | window |", "|---|---|---|---|---|---|"]
    for rec in ledger.records("experiment_result"):
        p = rec["payload"]
        L.append(f"| {p['verdict']} | {p['param']} | {p['from']} -> {p['to']} | {p['oos_delta_expectancy']:+.3f} | "
                 f"{', '.join(p['failed_gates']) or '-'} | {p['window']} |")
    return "\n".join(L) + "\n"
