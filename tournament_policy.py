"""Tournament staking policy (SIMULATION / OFFLINE ONLY — not connected to the scanner or any broker).

Tournaments rank players by ending balance, so a different staking plan fits them than ordinary trading:
this policy stakes a growing share of the (virtual) tournament balance after WINS (chain compounding)
and resets after a loss. It is deliberately kept apart from the ordinary bot: it must never be imported by
scanner.py, and nothing here places an order, registers for a tournament, or spends money.

Money safety: rebuys and entry fees cost REAL money. The policy can only *recommend* a rebuy, and only when
the owner has set an explicit budget and switched `owner_authorized_spending` on. Defaults: no rebuys.
"""
from dataclasses import dataclass, field, replace


@dataclass(frozen=True)
class TournamentConfig:
    start_balance: float = 200.0          # virtual balance each rebuy resets to
    payout: float = 0.83                  # net win per $1 staked (assumption; real value varies by asset)
    min_stake: float = 1.0                # tournaments allow $1 trades
    style: str = "all_in"                 # "all_in" | "partial" | "fixed"
    partial_fraction: float = 0.10        # share of balance staked per trade in "partial"
    fixed_stake: float = 1.0              # stake used by "fixed" (never changes with results)
    max_chain: int = 5                    # consecutive wins before the chain is banked/restarted
    bank_on_chain_complete: bool = True   # after a full chain: go conservative instead of restarting all-in
    target_balance: float = 0.0           # >0: go conservative once the balance reaches it
    conservative_fraction: float = 0.02   # share of balance staked once banked (floor: min_stake)
    # --- money-spending controls (all default to "never spend") ---
    owner_authorized_spending: bool = False
    rebuy_threshold: float = 0.0          # recommend a rebuy when balance < this (and a rebuy is allowed)
    rebuy_cost: float = 0.0               # REAL money per rebuy
    max_rebuys: int = 0
    rebuy_budget: float = 0.0             # hard cap on total real money spent on rebuys

    def validate(self):
        if self.style not in ("all_in", "partial", "fixed"):
            raise ValueError("style must be all_in, partial or fixed")
        if self.start_balance <= 0 or self.min_stake <= 0 or self.payout <= 0 or self.max_chain < 1:
            raise ValueError("start_balance, min_stake, payout and max_chain must be positive")
        if not (0 < self.partial_fraction <= 1 and 0 < self.conservative_fraction <= 1):
            raise ValueError("fractions must be in (0, 1]")
        if min(self.rebuy_cost, self.rebuy_budget, self.rebuy_threshold, self.target_balance) < 0 or self.max_rebuys < 0:
            raise ValueError("money settings cannot be negative")
        return self


@dataclass
class TournamentState:
    balance: float
    chain: int = 0
    phase: str = "aggressive"        # "aggressive" | "conservative" | "stopped"
    stop_reason: str = ""
    rebuys_used: int = 0
    money_spent: float = 0.0         # real money spent on rebuys (entry fee is the caller's concern)
    trades: int = 0
    peak: float = 0.0
    chains_completed: int = 0
    history: list = field(default_factory=list)


@dataclass(frozen=True)
class RebuyAdvice:
    allowed: bool
    reason: str


def new_state(cfg):
    cfg.validate()
    return TournamentState(balance=cfg.start_balance, peak=cfg.start_balance)


def next_stake(cfg, state):
    """Stake for the next trade, or None when the policy has stopped (or no stake is affordable)."""
    if state.phase == "stopped":
        return None
    if state.balance < cfg.min_stake:
        return None
    if state.phase == "conservative":
        stake = max(cfg.min_stake, cfg.conservative_fraction * state.balance)
    elif cfg.style == "fixed":
        stake = cfg.fixed_stake
    elif cfg.style == "partial":
        stake = max(cfg.min_stake, cfg.partial_fraction * state.balance)
    else:
        stake = state.balance
    return round(min(stake, state.balance), 2)


def rebuy_advice(cfg, state):
    """Whether a rebuy MAY be taken now. Never performs one; the owner-authorized caller must."""
    if not cfg.owner_authorized_spending:
        return RebuyAdvice(False, "spending not authorized by the owner")
    if state.rebuys_used >= cfg.max_rebuys:
        return RebuyAdvice(False, "maximum rebuys used")
    if state.money_spent + cfg.rebuy_cost > cfg.rebuy_budget + 1e-9:
        return RebuyAdvice(False, "rebuy budget would be exceeded")
    below = state.balance < max(cfg.rebuy_threshold, cfg.min_stake)
    if not below:
        return RebuyAdvice(False, "balance is above the rebuy threshold")
    if state.balance >= cfg.start_balance:
        return RebuyAdvice(False, "balance is not below the starting balance")
    return RebuyAdvice(True, "within authorized budget")


def apply_rebuy(cfg, state):
    """Record an owner-authorized rebuy (resets the balance). Refuses unless rebuy_advice allows it."""
    advice = rebuy_advice(cfg, state)
    if not advice.allowed:
        raise PermissionError(f"rebuy refused: {advice.reason}")
    state.rebuys_used += 1
    state.money_spent = round(state.money_spent + cfg.rebuy_cost, 2)
    state.balance = cfg.start_balance
    state.chain = 0
    state.phase = "aggressive"
    return state


def record_result(cfg, state, stake, outcome):
    """Update the state after a trade. outcome: 'win' | 'loss' | 'draw'. Returns the state."""
    if state.phase == "stopped":
        raise RuntimeError("policy is stopped")
    if outcome == "win":
        state.balance = round(state.balance + stake * cfg.payout, 2)
        if state.phase == "aggressive":
            state.chain += 1
    elif outcome == "loss":
        state.balance = round(state.balance - stake, 2)
        state.chain = 0
    elif outcome != "draw":
        raise ValueError("outcome must be win, loss or draw")
    state.trades += 1
    state.peak = max(state.peak, state.balance)
    state.history.append((stake, outcome, state.balance))
    if state.phase == "aggressive":
        if state.chain >= cfg.max_chain:
            state.chains_completed += 1
            state.chain = 0
            if cfg.bank_on_chain_complete:
                state.phase = "conservative"
        if cfg.target_balance > 0 and state.balance >= cfg.target_balance:
            state.phase = "conservative"
    if state.balance < cfg.min_stake and not rebuy_advice(cfg, state).allowed:
        state.phase, state.stop_reason = "stopped", "balance exhausted and no authorized rebuy left"
    return state
