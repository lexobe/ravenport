"""Illustrative downstream scorers. None of this is protocol (SPEC §7.6).

All scorers read only the indexed fact graph (facts.Order). They rank seller nodes. A node is the
owner when the owner fields are present (same-owner agents merge, self-dealing drops out, and a
sold agent starts over under its new owner), else the agent, else the wallet.

Primary sources, checked:
- EigenTrust: Kamvar, Schlosser, Garcia-Molina, WWW 2003, eq. 1 s_ij = sat - unsat, eq. 4 c_ij with
  the pre-trusted fallback p, eq. 5 t = (1-a) C^T t + a p. The paper gives no value for a.
- Personalized PageRank: Page, Brin, Motwani, Winograd, Stanford tech report 1999-66, §6: the source
  of rank E concentrated on chosen pages; their experiments use ||E||_1 = 0.15.
- Max-flow reputation: Cheng & Friedman, P2PECON 2005, as restated by the same authors in NetEcon
  2006: no nontrivial symmetric reputation function is sybilproof; max-flow is not rank-sybilproof
  but harder to manipulate. Value-sybilproofness of max-flow is checked by test_facts.py, not cited.
"""

from collections import defaultdict
from dataclasses import dataclass

import networkx as nx
import numpy as np

from facts import Order

DAY = 86_400


@dataclass(frozen=True)
class Cfg:
    use_owner: bool = True
    half_life_days: float | None = 30.0
    alpha: float = 0.15
    seeds: tuple = ()  # pre-trusted buyers: agent keys and wallets
    task_dedupe: bool = False  # candidate field _taskHash
    price_check: bool = False  # candidate field _price


@dataclass(frozen=True, slots=True)
class Row:
    buyer: str
    seller: str
    svc: float  # buyer's view of the seller: +1 satisfied, negative unsatisfied, 0 no signal
    pay: float  # seller's view of the buyer
    value: float  # cents at stake, or 1 when amounts are not recorded
    tw: float  # time weight


def node(o: Order, side: str, use_owner: bool) -> str | None:
    owner, agent, wallet = (o.client_owner, o.client_agent, o.client) if side == "client" else (
        o.contractor_owner, o.contractor_agent, o.contractor)
    if use_owner and owner is not None:
        return f"owner:{owner}"
    return agent or wallet


def rows(orders: dict[int, Order], cfg: Cfg) -> tuple[list[Row], dict[str, str]]:
    """Per-order signals. Returns rows and the current node of every seller agent/wallet."""
    now = max((o.t_closed or o.t_created or 0) for o in orders.values()) if orders else 0
    out, current, seen_tasks = [], {}, set()
    for oid in sorted(orders):
        o = orders[oid]
        b, s = node(o, "client", cfg.use_owner), node(o, "contractor", cfg.use_owner)
        if s is None or b is None:
            continue
        current[o.contractor_agent or o.contractor] = s
        if b == s or not o.accepted:  # self-dealing (SPEC §7.6); unaccepted orders can smear nobody (§7.4)
            continue
        if o.escrow == 0:
            continue  # nothing at stake
        if cfg.price_check and o.extra.get("_price") not in (None, o.escrow):
            continue
        if cfg.task_dedupe:
            task = (s, o.extra.get("_taskHash"))
            if task in seen_tasks:
                continue
            seen_tasks.add(task)
        value = float(o.escrow) if o.escrow is not None else 1.0
        if o.outcome == "settled":
            ratio = None
            if o.paid is not None and o.escrow:
                ratio = o.paid / o.escrow
            elif o.settle_actor in ("Client", "Timeout"):
                ratio = 1.0
            if ratio is None:
                svc, pay = -1.0, 0.0  # a negotiated split of unknown size reads as a failure
            elif ratio >= 0.5:
                svc, pay = 1.0, 1.0
                value = float(o.paid) if o.paid is not None else value
            else:
                svc, pay = -1.0, 0.0
        elif o.outcome == "forfeited":
            seller_forced = o.dispute_by == "contractor"
            svc, pay = (-2.0 if seller_forced else -1.0), (0.0 if seller_forced else -1.0)
        elif o.outcome == "cancelled":
            svc, pay = -1.0, 0.0  # after acceptance only the seller or a past-due client can cancel
        else:
            continue
        t = o.t_closed
        tw = 1.0 if cfg.half_life_days is None or t is None else 0.5 ** ((now - t) / (cfg.half_life_days * DAY))
        out.append(Row(b, s, svc, pay, value, tw))
    return out, current


def _seed_nodes(orders, cfg):
    ids = set(cfg.seeds)
    found = {node(o, "client", cfg.use_owner) for o in orders.values() if o.client_agent in ids or o.client in ids}
    return sorted(n for n in found if n is not None)


def settled_count(rs, **_):
    sc = defaultdict(float)
    for r in rs:
        if r.svc > 0:
            sc[r.seller] += r.tw
    return sc


def distinct_counterparties(rs, **_):
    best = defaultdict(float)
    for r in rs:
        if r.svc > 0:
            best[(r.seller, r.buyer)] = max(best[(r.seller, r.buyer)], r.tw)
    sc = defaultdict(float)
    for (s, _b), w in best.items():
        sc[s] += w
    return sc


def escrow_weighted(rs, **_):
    sc = defaultdict(float)
    for r in rs:
        sc[r.seller] += (1.0 if r.svc > 0 else -1.0) * r.value * r.tw
    return sc


def positive_rate(rs, **_):
    """Laplace-smoothed share of satisfied orders, the usual marketplace percent-positive."""
    sat, unsat = defaultdict(float), defaultdict(float)
    for r in rs:
        if r.svc > 0:
            sat[r.seller] += r.tw
        elif r.svc < 0:
            unsat[r.seller] += -r.svc * r.tw
    return {s: (sat[s] + 1) / (sat[s] + unsat[s] + 2) for s in set(sat) | set(unsat)}


def _graph(rs, signed: bool):
    """Directed rater -> ratee weights. signed: EigenTrust counts; else positive value only."""
    w = defaultdict(float)
    for r in rs:
        if signed:
            if r.svc:
                w[(r.buyer, r.seller)] += r.svc * r.tw
            if r.pay:
                w[(r.seller, r.buyer)] += r.pay * r.tw
        else:
            if r.svc > 0:
                w[(r.buyer, r.seller)] += r.value * r.tw
            if r.pay > 0:
                w[(r.seller, r.buyer)] += r.value * r.tw
    return w


def _power(w, seeds, alpha, clip):
    nodes = sorted({n for e in w for n in e} | set(seeds))
    if not seeds:
        return {}
    ix = {n: i for i, n in enumerate(nodes)}
    n = len(nodes)
    p = np.zeros(n)
    p[[ix[s] for s in seeds]] = 1.0 / len(seeds)
    m = np.zeros((n, n))
    for (i, j), v in w.items():
        m[ix[i], ix[j]] += v
    if clip:
        m = np.maximum(m, 0.0)  # eq. 2: max(s_ij, 0)
    rowsum = m.sum(axis=1)
    c = np.where(rowsum[:, None] > 0, m / np.where(rowsum > 0, rowsum, 1.0)[:, None], p[None, :])  # eq. 4
    t = p.copy()
    for _ in range(500):
        nxt = (1 - alpha) * c.T @ t + alpha * p  # eq. 5
        if np.abs(nxt - t).sum() < 1e-12:
            t = nxt
            break
        t = nxt
    return {nodes[i]: float(t[i]) for i in range(n)}


def eigentrust(rs, seeds=(), alpha=0.15, **_):
    return _power(_graph(rs, signed=True), seeds, alpha, clip=True)


def personalized_pagerank(rs, seeds=(), alpha=0.15, **_):
    return _power(_graph(rs, signed=False), seeds, alpha, clip=False)


def maxflow(rs, seeds=(), sellers=(), **_):
    """Reputation of v = max flow from a super-source over the seeds to v, capacities = paid value."""
    g = nx.DiGraph()
    for (i, j), v in sorted(_graph(rs, signed=False).items()):
        g.add_edge(i, j, capacity=v)
    src = "__source__"
    for s in seeds:
        g.add_edge(src, s)  # no capacity attribute = infinite
    sc = {}
    for v in sellers:
        if v in g and v != src and seeds and v not in seeds:
            sc[v] = nx.maximum_flow_value(g, src, v, flow_func=nx.algorithms.flow.boykov_kolmogorov)
        elif v in seeds:
            sc[v] = float("inf")
    return sc


SCORERS = {
    "settled_count": settled_count,
    "distinct_counterparties": distinct_counterparties,
    "escrow_weighted": escrow_weighted,
    "positive_rate": positive_rate,
    "eigentrust": eigentrust,
    "personalized_pagerank": personalized_pagerank,
    "maxflow": maxflow,
}
GRAPH_SCORERS = ("eigentrust", "personalized_pagerank", "maxflow")


def score_all(orders: dict[int, Order], cfg: Cfg, names=tuple(SCORERS)) -> tuple[dict, dict]:
    """Returns ({scorer: {seller node: score}}, {seller agent or wallet: current node})."""
    rs, current = rows(orders, cfg)
    seeds = _seed_nodes(orders, cfg)
    sellers = sorted(set(current.values()))
    out = {}
    for name in names:
        sc = SCORERS[name](rs, seeds=seeds, alpha=cfg.alpha, sellers=sellers)
        out[name] = {s: sc.get(s, 0.0) for s in sellers}
    return out, current
