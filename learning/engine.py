"""One learning cycle: ingest -> measure -> detect decay -> analyse losses -> hypothesise -> experiment -> forward-test -> report.

Everything that changes state goes through the ledger first. The cycle is idempotent and resumable: run it as often as you
like; with no new data it re-reports and runs no new experiments (tested hypotheses are remembered).
"""
import glob
import json
import os
import time
from dataclasses import dataclass, field

from backtest import load_candles_csv
from learning import analysis, evaluation, experiments, family, hypotheses, report
from learning.criteria import Criteria
from learning.ledger import Ledger
from learning.registry import Registry
from learning.safety import INVARIANTS, verify_scanner_invariants
from learning.store import SignalStore
from learning import production_replay

MIN_TRAIN_TRADES = 60       # below this, loss analysis is noise
RETEST_GROWTH = 1.3         # a rejected hypothesis is retried only after the data span grew by this factor


@dataclass
class Config:
    state_dir: str = "learning_state"
    history_dir: str = ""
    journal_paths: list = field(default_factory=list)
    repo_dir: str = "."
    max_experiments: int = 5
    resamples: int = 1500
    forward_min_trades: int = 50
    clock: object = time.time


def load_history(history_dir):
    candles, validation = {}, {}
    if history_dir and os.path.isdir(history_dir):
        for path in sorted(glob.glob(os.path.join(history_dir, "*.csv"))):
            asset = os.path.basename(path)[:-4]
            cs, check = production_replay.read_csv_source(path)
            validation[asset] = check
            if check.get("valid") and cs:
                candles[asset] = cs
    data = family.MarketData(candles)
    data.source_validation = validation
    return data


def _load_criteria(cfg, ledger):
    path = os.path.join(cfg.state_dir, "criteria.json")
    crit = Criteria()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            crit = Criteria(**json.load(handle))
    else:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(crit.to_dict(), handle, indent=1, sort_keys=True)
    last = ledger.records("criteria_set")
    if not last or last[-1]["payload"] != crit.to_dict():
        ledger.append("criteria_set", crit.to_dict())
    return crit


def _ingest_journals(store, cfg):
    n = 0
    for pattern in cfg.journal_paths:
        for path in sorted(glob.glob(pattern)):
            try:
                with open(path, encoding="utf-8") as handle:
                    n += store.ingest_journal(json.load(handle))
            except (OSError, ValueError):
                continue
    return n


def run_cycle(cfg):
    now = float(cfg.clock())
    os.makedirs(cfg.state_dir, exist_ok=True)
    ledger = Ledger(os.path.join(cfg.state_dir, "ledger.jsonl"), clock=cfg.clock)
    ok, problem = ledger.verify()
    if not ok:
        return {"aborted": f"ledger integrity check failed: {problem}", "ledger_ok": False}
    problems = verify_scanner_invariants(cfg.repo_dir) if cfg.repo_dir else []
    if problems:
        ledger.append("safety_block", {"problems": problems})
        return {"aborted": "execution safety invariants changed: " + "; ".join(problems), "ledger_ok": True}
    criteria = _load_criteria(cfg, ledger)
    registry = Registry(cfg.state_dir, ledger)
    if registry.baseline_id() is None:
        gid = registry.create(family.DEFAULT_PARAMS, None, "genesis: separate Z-score research family; NOT the deployed Strategy E rule", "genesis_unvalidated")
        registry.set_baseline(gid, "genesis seed: unvalidated Z-score research baseline; not a production strategy")

    store = SignalStore(os.path.join(cfg.state_dir, "signals.db"))
    mirror = os.path.join(cfg.state_dir, "signals.jsonl")
    restored = store.import_jsonl(mirror)                      # a fresh runner rebuilds its memory from the mirror
    live_new = _ingest_journals(store, cfg)
    data = load_history(cfg.history_dir)
    span = data.span()
    state = registry.state()
    base_id = state["baseline"]
    base_params = registry.params(base_id)
    # ---- forward tests of candidates that already passed the backtest gates ----
    cache = {}
    have_data = bool(data.candles) and span[1] > span[0]
    out = {"now": now, "ledger_ok": True, "restored_signals": restored, "new_live_signals": live_new, "criteria": criteria.to_dict(),
           "span": list(span), "experiments": [], "forward": [], "changes": []}
    if have_data:
        # This report is replayed through the exact production B/M/E/F signal functions.
        # It is historical candle evidence only and is never allowed to promote or change a live strategy.
        out["production_replay"] = production_replay.replay_production(data, criteria.payout)
        out["market_data_manifest"] = production_replay.write_manifest(
            cfg.history_dir, os.path.join(cfg.state_dir, "market_data_manifest.json"))
        verdicts = []
        for vid, v in registry.state()["versions"].items():
            if v["status"] != "backtest_validated":
                continue
            since = next((r["payload"]["evidence"].get("validated_at_ts") for r in reversed(ledger.records("version_status"))
                          if r["payload"]["id"] == vid and r["payload"]["status"] == "backtest_validated"), span[1])
            fw = experiments.forward_check(base_params, registry.params(vid), data, criteria, since, cfg.forward_min_trades)
            fw["version"] = vid
            out["forward"].append(fw)
            verdicts.append(fw)
            if fw["verdict"] == "REJECTED":
                registry.set_status(vid, "rejected", {"forward": fw})
                out["changes"].append({"rejected_in_forward_test": vid, "why": fw["reasons"]})
        winners = sorted((f for f in verdicts if f["verdict"] == "FORWARD_VALIDATED"), key=lambda f: -f["delta_expectancy"])
        if winners:                     # at most ONE promotion per cycle; the rest are re-tested against the new baseline next cycle
            fw = winners[0]
            registry.set_status(fw["version"], "promoted", {"forward": fw})
            registry.set_baseline(fw["version"], f"forward-validated: {fw['delta_expectancy']:+.3f} expectancy vs the previous baseline on unseen data")
            out["changes"].append({"promoted": fw["version"], "previous": base_id, "forward_gain": fw["delta_expectancy"]})
            base_id = fw["version"]
            base_params = registry.params(base_id)
    out.update({"baseline_id": base_id, "baseline_status": registry.state()["versions"][base_id]["status"]})

    if have_data:
        sigs = family.replay(base_params, data, version_id=base_id)
        store.ingest_replay(sigs, f"replay:{base_id}")
        trades = family.trades(base_params, sigs)
        cache[json.dumps(base_params, sort_keys=True)] = trades
        cut, _ = experiments.split_points(span)
        train, oos = [t for t in trades if t["ts"] < cut], [t for t in trades if t["ts"] >= cut]
        out["baseline_all"] = evaluation.evaluate(trades, criteria)
        out["baseline_oos"] = evaluation.evaluate(oos, criteria, n_tests=1)
        out["baseline_breakdown"] = evaluation.breakdown(oos, criteria.payout, ("regime", "tempo", "quality", "direction", "hour"))
        out["deterioration"] = evaluation.detect_deterioration(trades, criteria)
        if out["deterioration"]["status"] == "DETERIORATING":
            ledger.append("deterioration_alert", {"version": base_id, "details": out["deterioration"]["reasons"]})
    out["broker_confirmed"] = {strategy: store.broker_summary(strategy) for strategy in ("B", "M", "E", "F")}
    live = [o for o in store.observations(strategy="E", source="live_journal") if o["expiry"] == 2]
    if live:
        out["live_E"] = evaluation.evaluate(live, criteria)
        out["live_E_deterioration"] = evaluation.detect_deterioration(live, criteria)

    # ---- research: analyse losses, hypothesise, run controlled experiments ----
    if have_data:
        base_trades = cache.get(json.dumps(base_params, sort_keys=True)) or family.trades(base_params, family.replay(base_params, data))
        cut, _ = experiments.split_points(span)
        train = [t for t in base_trades if t["ts"] < cut]
        out["analysis"] = analysis.analyze(train, criteria.payout, base_params) if len(train) >= MIN_TRAIN_TRADES else {
            "note": f"only {len(train)} training trades (need {MIN_TRAIN_TRADES}); exploring alternatives without loss-analysis leads"}
        span_days = (span[1] - span[0]) / 86400.0
        tested = {}
        for r in ledger.records("experiment_registered"):
            tested[r["payload"]["hypothesis"]["id"]] = max(tested.get(r["payload"]["hypothesis"]["id"], 0), r["payload"]["span_days"])
        fresh_ids = {h for h, d in tested.items() if span_days < d * RETEST_GROWTH}
        proposals = hypotheses.load_proposals(os.path.join(cfg.state_dir, "proposals.json"))
        todo = hypotheses.generate(base_id, base_params, out["analysis"], fresh_ids, proposals, cfg.max_experiments)
        win = experiments.window_id(cut, span[1])
        for h in todo:
            prior = sum(1 for r in ledger.records("experiment_result") if r["payload"].get("window") == win)
            ledger.append("experiment_registered", {"hypothesis": {k: h[k] for k in ("id", "parent", "param", "value", "rationale", "source")},
                                                    "span_days": round(span_days, 2), "window": win, "baseline": base_id,
                                                    "design": {"train_fraction": experiments.TRAIN_FRACTION, "folds": experiments.FOLDS,
                                                               "margin": experiments.MARGIN, "alpha": experiments.ALPHA,
                                                               "min_oos_trades": experiments.MIN_OOS_TRADES}})
            vid = registry.create(h["candidate_params"], base_id, {k: h[k] for k in ("id", "param", "value", "rationale", "source")})
            if registry.state()["versions"][vid]["status"] != "candidate":
                continue
            res = experiments.run_experiment(base_params, h["candidate_params"], data, criteria, prior, cache, cfg.resamples)
            res.update({"hypothesis_id": h["id"], "version": vid, "baseline": base_id})
            ledger.append("experiment_result", res)
            if res["verdict"] == "BACKTEST_VALIDATED":
                registry.set_status(vid, "backtest_validated", {"validated_at_ts": span[1], "oos_delta": res["oos_delta_expectancy"]})
            else:
                registry.set_status(vid, "rejected", {"failed_gates": res["failed_gates"]})
            out["experiments"].append({"hypothesis": {k: h[k] for k in ("id", "param", "value", "rationale", "source")}, "version": vid, **{
                k: res[k] for k in ("verdict", "failed_gates", "oos_delta_expectancy", "train_delta_expectancy", "overfit_warning", "gates", "luck_check_candidate_oos")}})

    out["counts"] = store.counts()
    store.db.commit()
    store.export_jsonl(mirror)
    store.close()
    registry.write_cache()
    out["state"] = registry.state()
    out["ledger_head"] = ledger.head()
    out["invariants"] = INVARIANTS
    text = report.render(out, ledger)
    rdir = os.path.join(cfg.state_dir, "reports")
    os.makedirs(rdir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now))
    for name in (f"{stamp}.md", "latest.md"):
        with open(os.path.join(rdir, name), "w", encoding="utf-8") as handle:
            handle.write(text)
    with open(os.path.join(cfg.state_dir, "knowledge.md"), "w", encoding="utf-8") as handle:
        handle.write(report.knowledge(ledger))
    ledger.append("cycle_report", {"report": f"reports/{stamp}.md", "baseline": base_id, "experiments": len(out["experiments"]),
                                   "changes": out["changes"]})
    out["report_path"] = os.path.join(rdir, "latest.md")
    return out
