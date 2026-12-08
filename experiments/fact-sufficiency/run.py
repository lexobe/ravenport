"""Regenerates results.json for the fact-sufficiency experiment.

    .venv/bin/python run.py                 # full run, about 10 minutes on 2 cores
    .venv/bin/python run.py --quick         # smaller grids and fewer seeds, for a smoke test

Every number in results.json comes from this file and the seed. Claims carry their verdict, the
thresholds used to decide it, and the results.json path of their evidence.
"""

import argparse
import json
import random
import sys
import time

import numpy as np

import facts
import market
import scorers
from market import DAY, GAS_SWEEP, UNIT_USD

K = 10  # top-k that attackers aim for
SCORER_NAMES = tuple(scorers.SCORERS)
COUNT_SCORERS = ("settled_count", "distinct_counterparties", "escrow_weighted", "positive_rate")
GRAPH = scorers.GRAPH_SCORERS
MALICIOUS = ("wash_same_owner", "wash_distinct_owner", "wash_unbound", "wash_zero_escrow", "ring", "sybil_flood",
             "attack_edges", "exit_scam", "agent_sale")
CANDIDATE_CFG = {"plus_price_commitment": dict(price_check=True), "plus_taskHash": dict(task_dedupe=True)}


def log(*a):
    print(f"[{time.strftime('%H:%M:%S')}]", *a, file=sys.stderr, flush=True)


def seed_ids(world, n=10):
    return tuple(x for tup in world.seeds[:n] for x in tup if x)


def evaluate(logs, world, ab=facts.FULL, names=SCORER_NAMES, n_seeds=10, **cfg):
    orders = facts.index(facts.apply(logs, ab))
    sc, current = scorers.score_all(orders, scorers.Cfg(seeds=seed_ids(world, n_seeds), **cfg), names)
    return sc, current, orders


def label(world, node):
    return world.label.get(node.removeprefix("owner:"))


def auc(pos, neg):
    if not pos or not neg:
        return None
    p, n = np.array(pos)[:, None], np.array(neg)[None, :]
    return float(((p > n).sum() + 0.5 * (p == n).sum()) / (p.size * n.size))


def rank(scores, node):
    s = scores[node]
    return 1 + sum(1 for k, v in scores.items() if k != node and v >= s)


def spearman(x, y):
    rx, ry = np.argsort(np.argsort(x)), np.argsort(np.argsort(y))
    return float(np.corrcoef(rx, ry)[0, 1])


def r4(x):
    return None if x is None else round(float(x), 4)


def mean_sd(xs):
    xs = [x for x in xs if x is not None]
    return dict(mean=r4(np.mean(xs)), sd=r4(np.std(xs)), n=len(xs)) if xs else None


# ---------------------------------------------------------------- E0, E1: honest baseline and mixed market


def baseline(seeds):
    out = {n: [] for n in SCORER_NAMES}
    for s in seeds:
        w = market.honest_market(s)
        sc, current, _ = evaluate(w.chain.finalize(), w)
        for name in SCORER_NAMES:
            pairs = [(sc[name][current[a]], q) for a, q in w.quality.items() if a in current]
            out[name].append(spearman([p[0] for p in pairs], [p[1] for p in pairs]))
    return {n: mean_sd(v) for n, v in out.items()}


def mixed_world(seed):
    w = market.honest_market(seed, n_exit_scam=3, n_agent_sale=2)
    rng = random.Random(f"{seed}:mixed")
    for mode in ("same_owner", "distinct_owner", "unbound", "zero_escrow"):
        for _ in range(2):
            market.wash(w, rng, 40, 4, mode)
    market.ring(w, rng, 200, 5)
    market.sybil_flood(w, rng, 240, 6, 12)
    for _ in range(2):
        market.attack_edges(w, rng, 10, m=60)
    honest = sorted((s for s in w.sellers if s.kind == "honest"), key=lambda s: -s.appeal)
    market.grief(w, rng, honest[1], 4, "forfeit")
    market.grief(w, rng, honest[2], 8, "refund_extortion")
    zf = market.zero_escrow_forfeits(w, rng, 20)
    return w, zf


def metrics(world, sc, current):
    """AUC of honest vs malicious seller nodes (all and per type), and Spearman of score vs hidden quality."""
    quality = {}
    for s in world.sellers:
        if s.kind == "honest":
            for ident in (s.party.key, *s.wallets):
                if ident in current:
                    quality[current[ident]] = s.quality
    out = {}
    for name, sco in sc.items():
        by = {}
        for node, v in sco.items():
            by.setdefault(label(world, node), []).append(v)
        honest = by.get("honest", [])
        q = [(sco[n], quality[n]) for n in sorted(quality) if n in sco]
        out[name] = dict(all=auc(honest, [v for t in MALICIOUS for v in by.get(t, [])]),
                         quality_spearman=spearman([a for a, _ in q], [b for _, b in q]),
                         honest_zero_share=sum(v <= 0 for v in honest) / len(honest),  # cold start: honest looks unknown
                         **{t: auc(honest, by.get(t, [])) for t in MALICIOUS})
    return out


VARIANTS = ([(ab.name, ab, {}) for ab in facts.ABLATIONS]
            + [(ab.name, ab, CANDIDATE_CFG[ab.name]) for ab in facts.CANDIDATES]
            + [("half_life_7d", facts.FULL, dict(half_life_days=7.0)), ("no_decay", facts.FULL, dict(half_life_days=None))])


def mixed(seeds):
    raw = {name: {n: {} for n in SCORER_NAMES} for name, _, _ in VARIANTS}
    zero_forfeit = None
    for s in seeds:
        w, zf = mixed_world(s)
        logs = w.chain.finalize()
        for vname, ab, cfg in VARIANTS:
            sc, current, orders = evaluate(logs, w, ab, **cfg)
            for name, d in metrics(w, sc, current).items():
                for t, v in d.items():
                    raw[vname][name].setdefault(t, []).append(v)
            if ab is facts.FULL and not cfg and zero_forfeit is None:
                mine = [o for o in orders.values() if o.contractor_agent == zf.targets[0]]
                zero_forfeit = dict(forfeited_records=sum(o.outcome == "forfeited" for o in mine),
                                    forfeited_amount_total=sum(o.escrow or 0 for o in mine if o.outcome == "forfeited"),
                                    spend=zf.spend.as_dict())
        log("mixed seed", s)
    table = {ab: {n: {t: mean_sd(v) for t, v in d.items()} for n, d in per.items()} for ab, per in raw.items()}
    full = raw["full"]
    delta = {}
    for ab, per in raw.items():
        delta[ab] = {}
        for n, d in per.items():
            diffs = {t: [b - a for a, b in zip(full[n][t], v) if a is not None and b is not None] for t, v in d.items()}
            delta[ab][n] = {t: dict(mean_sd(x), same_sign=all(y > 0 for y in x) or all(y < 0 for y in x))
                            for t, x in diffs.items() if x}
    return table, delta, zero_forfeit


# ---------------------------------------------------------------- E2: attacker spend to reach the top-k

ATTACKS = {  # wash attackers use one fresh buyer per order, the dominant strategy against dedupe
    "wash_same_owner": lambda w, rng, x: market.wash(w, rng, x, x, "same_owner"),
    "wash_distinct_owner": lambda w, rng, x: market.wash(w, rng, x, x, "distinct_owner"),
    "wash_unbound": lambda w, rng, x: market.wash(w, rng, x, x, "unbound"),
    "wash_zero_escrow": lambda w, rng, x: market.wash(w, rng, x, x, "zero_escrow"),
    "ring": lambda w, rng, x: market.ring(w, rng, x, 5),
    "attack_edges": lambda w, rng, x: market.attack_edges(w, rng, x, m=200),
}
ATTACK_ABLATIONS = {
    "full": tuple(ATTACKS),
    "owner_fields": ("wash_same_owner",),
    "escrow_amounts": ("wash_unbound", "wash_zero_escrow", "attack_edges"),
}


def attacked(base, seed, attack, x):
    w = market.fork(base)
    att = ATTACKS[attack](w, random.Random(f"{seed}:{attack}"), x)
    return w, att, w.chain.finalize()


def target_ranks(w, att, logs, ab, names):
    sc, current, _ = evaluate(logs, w, ab, names)
    nodes = [current[t] for t in att.targets if t in current]
    return {n: min(rank(sc[n], v) for v in nodes) if nodes else None for n in names}


def search(base, seed, attack, ab, grid):
    """Smallest attack size that puts a target in the top-k, per scorer: grid scan, then bisection."""
    cache = {}

    def at(x, names):
        if x not in cache:
            w, att, logs = attacked(base, seed, attack, x)
            cache[x] = (w, att, logs, {})
        w, att, logs, ranks = cache[x]
        missing = [n for n in names if n not in ranks]
        if missing:
            ranks.update(target_ranks(w, att, logs, ab, missing))
        return ranks, att.spend

    out, lo = {}, {n: 0 for n in SCORER_NAMES}
    pending = list(SCORER_NAMES)
    for x in grid:
        if not pending:
            break
        ranks, _ = at(x, pending)
        for n in list(pending):
            if ranks[n] is not None and ranks[n] <= K:
                out[n] = x
                pending.remove(n)
            else:
                lo[n] = x
    for n, hi in list(out.items()):
        a = lo[n]
        while hi - a > max(1, a // 8):
            mid = (a + hi) // 2
            r = at(mid, [n])[0][n]
            if r is not None and r <= K:
                hi = mid
            else:
                a = mid
        out[n] = hi
    res = {}
    for n in SCORER_NAMES:
        x = out.get(n)
        ranks, spend = at(x if x is not None else grid[-1], [n])
        res[n] = dict(x_star=x, rank_at_x=ranks[n], max_tested=grid[-1], spend=spend.as_dict())
    return res


# ---------------------------------------------------------------- E3: Sybil scaling


def sybil_scaling(seed, buyer_grid, seller_grid):
    base = market.honest_market(seed)
    out = dict(buyers={}, sellers={})
    for mode in ("unbound", "distinct_owner"):
        out["buyers"][mode] = {}
        for s in buyer_grid:
            w = market.fork(base)
            att = market.wash(w, random.Random(f"{seed}:scale:{mode}"), 128, s, mode)
            out["buyers"][mode][str(s)] = target_ranks(w, att, w.chain.finalize(), facts.FULL, SCORER_NAMES)
    for s in seller_grid:
        w = market.fork(base)
        att = market.sybil_flood(w, random.Random(f"{seed}:flood"), 256, s, 2 * s)
        sc, current, _ = evaluate(w.chain.finalize(), w)
        mine = {current[t] for t in att.targets if t in current}
        out["sellers"][str(s)] = {n: sum(1 for v in sorted(sc[n], key=lambda k: -sc[n][k])[:K] if v in mine)
                                  for n in SCORER_NAMES}
    log("sybil scaling done")
    return out


# ---------------------------------------------------------------- E4: griefing


def griefing(seed, grid, ablations=("full", "settlement_amounts", "dispute_raiser")):
    base = market.honest_market(seed)
    abl = {a.name: a for a in facts.ABLATIONS}
    sc, current, _ = evaluate(base.chain.finalize(), base)
    seeds = set(scorers._seed_nodes(facts.index(base.chain.finalize()), scorers.Cfg(seeds=seed_ids(base))))
    by_node = {current[s.party.key]: s for s in base.sellers if s.party.key in current}
    victims = {}
    for name in SCORER_NAMES:
        ordered = [v for v in sorted(sc[name], key=lambda k: -sc[name][k]) if v in by_node and v not in seeds]
        victims.setdefault(by_node[ordered[2]].party.key, []).append(name)
    out = {name: {} for name in SCORER_NAMES}
    for vkey, names in victims.items():
        victim = next(s for s in base.sellers if s.party.key == vkey)
        for mode in ("forfeit", "refund_extortion"):
            todo = {(n, ab) for n in names for ab in ablations}
            for x in grid:
                if not todo:
                    break
                w = market.fork(base)
                att = market.grief(w, random.Random(f"{seed}:grief:{mode}"), victim, x, mode)
                logs = w.chain.finalize()
                for ab in ablations:
                    mine = sorted(n for n, a in todo if a == ab)
                    if not mine:
                        continue
                    s2, cur2, _ = evaluate(logs, w, abl[ab], tuple(mine))
                    for n in mine:
                        if rank(s2[n], cur2[victim.party.key]) > K:
                            out[n][f"{mode}/{ab}"] = dict(n_star=x, spend=att.spend.as_dict())
                            todo.discard((n, ab))
            for n, ab in todo:
                out[n][f"{mode}/{ab}"] = dict(n_star=None, spend=None)
        for n in names:
            for v in out[n].values():
                v.update(max_tested=grid[-1], victim_price_usd=victim.price / 100)
        log("griefing victim", vkey, names)
    return out


# ---------------------------------------------------------------- E5: exit scams and sold agents


EXIT_CONDITIONS = {"full": ("full", {}), "full_half_life_7d": ("full", dict(half_life_days=7.0)),
                   "timestamps": ("timestamps", {}), "owner_fields": ("owner_fields", {})}


def exit_scams(seed, step_days=2, conditions=tuple(EXIT_CONDITIONS)):
    turn, end_day = 40, 60
    w = market.honest_market(seed, n_exit_scam=3, n_agent_sale=3, turn_day=turn)
    logs = w.chain.finalize()
    truth = facts.index(logs)
    abl = {a.name: a for a in facts.ABLATIONS}
    bad = [s for s in w.sellers if s.kind != "honest"]
    loss = {s.party.key: [] for s in bad}  # (placed_at, buyer loss in cents, seller_forced_forfeit)
    for o in truth.values():
        if o.contractor_agent in loss and o.t_created >= turn * DAY:
            lost = o.paid if o.outcome == "settled" else (o.escrow if o.outcome == "forfeited" else 0)
            loss[o.contractor_agent].append((o.t_created, lost or 0, o.outcome == "forfeited" and o.dispute_by == "contractor"))
    days = list(range(turn, end_day + 1, step_days))
    out = {}
    for cond in conditions:
        ranks = {s.party.key: {n: [] for n in SCORER_NAMES} for s in bad}
        for d in days:
            cut = [lg for lg in logs if lg.ts <= d * DAY]
            ab, cfg = EXIT_CONDITIONS[cond]
            sc, current, _ = evaluate(cut, w, abl[ab], **cfg)
            for s in bad:
                node = current.get(s.party.key)
                for n in SCORER_NAMES:
                    ranks[s.party.key][n].append(rank(sc[n], node) if node in sc[n] else None)
        res = {}
        for s in bad:
            per = {}
            for n in SCORER_NAMES:
                rs = ranks[s.party.key][n]
                in_top = rs[0] is not None and rs[0] <= K
                det = next((d for d, r in zip(days, rs) if r is None or r > K), None)
                cutoff = (det if det is not None else end_day + 1) * DAY
                per[n] = dict(rank_at_turn=rs[0], in_top_k_at_turn=in_top, detected_day=det,
                              victim_loss_usd=round(sum(l for t, l, _ in loss[s.party.key] if t < cutoff) / 100, 2))
            res[f"{s.kind}:{s.party.key}"] = per
        out[cond] = res
        log("exit scams", cond)
    forced = sum(l for v in loss.values() for _, l, f in v if f)
    total = sum(l for v in loss.values() for _, l, _ in v)
    return dict(turn_day=turn, end_day=end_day, step_days=step_days, by_condition=out,
                buyer_loss_usd_total=total / 100, buyer_loss_usd_seller_forced_forfeit=forced / 100)


def seed_sensitivity(seed, counts=(1, 3, 10, 30)):
    w, _ = mixed_world(seed)
    logs = w.chain.finalize()
    out = {}
    for c in counts:
        sc, current, _ = evaluate(logs, w, facts.FULL, GRAPH, n_seeds=c)
        out[str(c)] = {n: dict(auc=r4(v["all"]), honest_zero_share=r4(v["honest_zero_share"]))
                       for n, v in metrics(w, sc, current).items()}
    return out


# ---------------------------------------------------------------- claims


def claims(R):
    C = []
    seed = R["meta"]["seed"]

    def claim(cid, statement, verdict, evidence, rule, spec=None):
        C.append(dict(id=cid, statement=statement, spec=spec, verdict=verdict, rule=rule, evidence=evidence,
                      reproduce=f"cd experiments/fact-sufficiency && .venv/bin/python run.py --seed {seed} && "
                                f"jq '.claims[] | select(.id==\"{cid}\")' results.json"))

    def V(ok):
        return "VERIFIED" if ok else "NOT VERIFIED"

    ac = R["attack_cost"]

    def xs(ab, att):
        return {n: ac[ab][att][n]["x_star"] for n in SCORER_NAMES}

    def usd(ab, att, n, g="1.0"):
        return ac[ab][att][n]["spend"]["usd_by_gas_multiplier"][g]

    full_same, nofield_same = xs("full", "wash_same_owner"), xs("owner_fields", "wash_same_owner")
    claim("owner_fields_stop_same_owner_wash",
          "With the OrderPlaced owner fields, wash trading between agents of one owner never reaches the top-k; "
          "without them it does for every count-based scorer.",
          V(all(v is None for v in full_same.values()) and all(nofield_same[n] is not None for n in COUNT_SCORERS)),
          dict(full=full_same, without_owner_fields=nofield_same,
               usd_central_without=({n: usd("owner_fields", "wash_same_owner", n) for n in COUNT_SCORERS})),
          "full x_star is None for every scorer and ablated x_star is set for every count scorer", "§5.7, §7.6")

    unb = xs("full", "wash_unbound")
    mints = {n: ac["full"]["wash_unbound"][n]["spend"]["units"].get("mint_agent", 0) for n in COUNT_SCORERS}
    claim("empty_client_slot_evades_owner_check",
          "Leaving the client agent slot empty, which service listings allow, hides that buyer and seller share an "
          "owner, so every count-based scorer is reached while minting only the target agent.",
          V(all(unb[n] is not None for n in COUNT_SCORERS) and set(mints.values()) == {1}),
          dict(x_star=unb, mint_agent_units=mints, usd_central={n: usd("full", "wash_unbound", n) for n in COUNT_SCORERS}),
          "x_star set for every count scorer and exactly one mint (the target)", "§5.4 step 1, §7.6")

    gas_only = {}
    for att in ("wash_distinct_owner", "wash_unbound"):
        for n in COUNT_SCORERS:
            r = ac["full"][att][n]
            gas_only[f"{att}/{n}"] = dict(x_star=r["x_star"], usd_central=usd("full", att, n),
                                          gas_usd_central=r["spend"]["gas_usd_central"],
                                          escrow_burned=r["spend"]["escrow_burned_usd"], paid_to_honest=r["spend"]["paid_to_honest_usd"])
    ring = {n: dict(x_star=ac["full"]["ring"][n]["x_star"], usd_central=usd("full", "ring", n)) for n in SCORER_NAMES}
    claim("count_scorers_fall_to_gas_only_wash",
          "Count and value scorers (settled count, distinct counterparties, escrow-weighted, positive rate) reach the "
          "top-k through disguised wash trading that burns no escrow and pays no one outside the attacker.",
          V(all(v["x_star"] is not None and v["escrow_burned"] == 0 and v["paid_to_honest"] == 0 for v in gas_only.values())),
          dict(wash=gas_only, ring_of_5_for_reference=ring),
          "every (attack, count scorer) pair has x_star set with zero escrow burned and zero paid out", "§7.6, §8")

    pure = {f"{att}/{n}": ac["full"][att][n]["x_star"] for att in ("wash_distinct_owner", "wash_unbound", "ring") for n in GRAPH}
    claim("seeded_graph_scorers_resist_pure_wash",
          "Seed-based graph scorers (EigenTrust, personalized PageRank, max-flow) keep pure wash trading and a "
          "collusion ring out of the top-k at every tested volume.",
          V(all(v is None for v in pure.values())), dict(x_star=pure, max_tested=R["meta"]["grid"][-1]),
          "x_star is None up to the largest tested volume", "§7.6")

    edges = {}
    for n in GRAPH:
        r = ac["full"]["attack_edges"][n]
        tot = usd("full", "attack_edges", n)
        edges[n] = dict(x_star=r["x_star"], usd_central=tot, paid_to_honest=r["spend"]["paid_to_honest_usd"],
                        share_paid=r4(r["spend"]["paid_to_honest_usd"] / tot) if r["x_star"] is not None and tot else None,
                        without_escrow_amounts=dict(x_star=ac["escrow_amounts"]["attack_edges"][n]["x_star"],
                                                    usd_central=usd("escrow_amounts", "attack_edges", n)))
    found = [v for v in edges.values() if v["x_star"] is not None]
    claim("graph_attack_cost_is_real_payment",
          "Against seed-based graph scorers the tested route to the top-k is buying real services from honest sellers, "
          "and those payments are at least 90% of the cost at the central gas point.",
          "INCONCLUSIVE" if not found else V(all(v["share_paid"] >= 0.9 for v in found)),
          edges, "share_paid >= 0.9 for every graph scorer the attack reached", "§7.4, §8")

    wash_cost = {n: min((usd("full", a, n), a) for a in ("wash_distinct_owner", "wash_unbound")
                        if ac["full"][a][n]["x_star"] is not None) for n in COUNT_SCORERS
                 if any(ac["full"][a][n]["x_star"] is not None for a in ("wash_distinct_owner", "wash_unbound"))}
    edge_cost = {n: v["usd_central"] for n, v in edges.items() if v["x_star"] is not None}
    cross = {}
    for n, (c, a) in wash_cost.items():
        sp = ac["full"][a][n]["spend"]
        gas = sp["gas_usd_central"]
        fixed = c - gas
        cross[n] = dict(attack=a, usd_central=c, gas_usd_central=gas,
                        usd_by_gas_multiplier=sp["usd_by_gas_multiplier"],
                        multiplier_to_match_cheapest_graph_attack=r4((min(edge_cost.values()) - fixed) / gas) if edge_cost else None)
    gaps = []
    if wash_cost and edge_cost:
        gaps.append(min(edge_cost.values()) / max(c for c, _ in wash_cost.values()))
    for sd in R["attack_cost_spread"].get("wash_unbound", {}):
        w_ = [v["usd_central"] for n, v in R["attack_cost_spread"]["wash_unbound"][sd].items() if n in COUNT_SCORERS and v["x_star"]]
        e_ = [v["usd_central"] for n, v in R["attack_cost_spread"]["attack_edges"][sd].items() if n in GRAPH and v["x_star"]]
        if w_ and e_:
            gaps.append(min(e_) / max(w_))
    claim("gas_is_not_the_sybil_barrier",
          "At the measured central gas point, wash trading a count scorer into the top-k costs at least 100x less than "
          "the attack-edge route into a graph scorer's top-k, on every seed searched; gas would have to rise by the "
          "reported multiplier to close the gap.",
          "INCONCLUSIVE" if not gaps else V(min(gaps) >= 100),
          dict(count_scorers=cross, graph_scorers_usd_central=edge_cost, cost_gap_per_seed=[r4(x) for x in gaps],
               other_seeds=R["attack_cost_spread"], gas_multipliers=R["meta"]["gas_multipliers"]),
          "min over seeds of (cheapest graph attack / dearest count-scorer wash) >= 100 at multiplier 1", "§8")

    zf, zfa = xs("full", "wash_zero_escrow"), xs("escrow_amounts", "wash_zero_escrow")
    claim("escrow_amount_filters_zero_value_orders",
          "Zero-escrow wash orders move no scorer when amounts are recorded, and move count scorers when they are not.",
          V(all(v is None for v in zf.values()) and any(zfa[n] is not None for n in COUNT_SCORERS)),
          dict(full=zf, without_amounts=zfa), "full all None, ablated at least one count scorer set", "§5.7, §7.2")

    z = R["zero_escrow_forfeit"]
    claim("forfeits_are_costly_to_fake",
          "SPEC §7.6: a forfeit requires both parties to pay a cost after acceptance, so it is harder to fake than a settlement.",
          V(z["forfeited_amount_total"] > 0 or z["spend"]["escrow_burned_usd"] > 0),
          z, "NOT VERIFIED when Forfeited records exist with total amount 0 and gas-only spend", "§7.6")

    g = R["griefing"]
    ext = {n: g[n]["refund_extortion/full"] for n in SCORER_NAMES}
    forf = {n: g[n]["forfeit/full"] for n in SCORER_NAMES}
    claim("smear_costs_the_escrow",
          "SPEC §7.4 residual risk: pushing an accepted honest seller out of the top-k costs the griefer the escrow it burns.",
          V(not any(v["n_star"] is not None and v["spend"]["escrow_burned_usd"] == 0 for v in ext.values())),
          dict(refund_extortion=ext, forfeit=forf),
          "NOT VERIFIED when a 0-payout negotiated settlement the victim signs (no escrow burned) pushes it out for some scorer",
          "§7.4")

    immune = ("settled_count", "distinct_counterparties", *GRAPH)
    claim("positive_and_seeded_scorers_resist_smear",
          "Positive-only counts and seed-based graph scorers keep the victim in the top-k against every tested number of "
          "griefing orders, in both forfeit and refund-extortion modes.",
          V(all(g[n][k]["n_star"] is None for n in immune for k in ("forfeit/full", "refund_extortion/full"))),
          {n: {k: g[n][k]["n_star"] for k in ("forfeit/full", "refund_extortion/full")} for n in SCORER_NAMES},
          "n_star is None for every listed scorer and mode", "§7.4, §7.6")

    sa = {n: {k: g[n][k]["n_star"] for k in g[n]} for n in SCORER_NAMES}
    claim("settlement_amounts_bound_smear",
          "Dropping settlement amounts makes some scorer cheaper to smear (fewer griefing orders needed).",
          V(any(sa[n][f"{m}/settlement_amounts"] is not None and
                (sa[n][f"{m}/full"] is None or sa[n][f"{m}/settlement_amounts"] < sa[n][f"{m}/full"])
                for n in SCORER_NAMES for m in ("forfeit", "refund_extortion"))),
          sa, "some scorer and mode needs fewer griefing orders without amounts", "§7.2")

    runs = [r["by_condition"] for r in R["exit_scam"].values()]

    def total_loss(cond, kind):
        return round(sum(per[n]["victim_loss_usd"] for ex in runs for k, per in ex[cond].items() if k.startswith(kind)
                         for n in SCORER_NAMES if ex["full"][k][n]["in_top_k_at_turn"]), 2)

    lt = {c: total_loss(c, "exit_scam") for c in ("full", "full_half_life_7d", "timestamps")}
    rec = {n: dict(auc_delta=R["ablation_delta"]["half_life_7d"][n]["all"]["mean"],
                   quality_delta=R["ablation_delta"]["half_life_7d"][n]["quality_spearman"]["mean"]) for n in SCORER_NAMES}
    best = min(lt["full"], lt["full_half_life_7d"])
    claim("timestamps_speed_exit_scam_detection",
          "Block timestamps let a recency-weighted scorer drop exit scammers from the top-k sooner: with the better of a "
          "30-day or 7-day half-life, victims lose at least 20% less than without timestamps.",
          "INCONCLUSIVE" if lt["timestamps"] == 0 else V(best <= 0.8 * lt["timestamps"]),
          dict(victim_loss_usd=lt, half_life_7d_cost_in_mixed_market=rec),
          "min(loss 30d, loss 7d) <= 0.8 x loss without timestamps, summed over scorers with the scammer in the top-k at the turn",
          "§7.2")

    ls = dict(full=total_loss("full", "agent_sale"), without_owner_fields=total_loss("owner_fields", "agent_sale"))
    claim("owner_fields_expose_sold_agents",
          "Because OrderPlaced records the owner at order time, a scorer can restart a sold agent's history, and victims "
          "of a bought reputation lose at least 20% less than without the owner fields.",
          "INCONCLUSIVE" if ls["without_owner_fields"] == 0 else V(ls["full"] <= 0.8 * ls["without_owner_fields"]),
          ls, "loss with owner fields <= 0.8 x loss without", "§5.7, §7.1")

    e5 = {k: round(sum(r[k] for r in R["exit_scam"].values()), 2)
          for k in ("buyer_loss_usd_total", "buyer_loss_usd_seller_forced_forfeit")}
    claim("seller_forced_forfeit_burns_buyer_escrow",
          "After accepting, a seller can raise a dispute and stay silent so the buyer's whole escrow is forfeited; the "
          "buyer has no protection equal to the seller's, and DisputeRaised.by is the only fact that shows who started it.",
          V(e5["buyer_loss_usd_seller_forced_forfeit"] > 0),
          dict(buyer_loss_usd_total=e5["buyer_loss_usd_total"],
               buyer_loss_usd_seller_forced_forfeit=e5["buyer_loss_usd_seller_forced_forfeit"],
               seller_cost_usd_central=UNIT_USD["seller_forced_forfeit"][0]),
          "buyer escrow was burned through seller-raised disputes in the exit-scam market", "§7.4")

    d = R["ablation_delta"]
    for ab in [a.name for a in facts.ABLATIONS if a is not facts.FULL]:
        ev = {n: dict(auc=d[ab][n]["all"], quality_spearman=d[ab][n]["quality_spearman"]) for n in SCORER_NAMES}
        used = any(abs(v[m]["mean"]) >= 0.01 and v[m]["same_sign"] for v in ev.values() for m in ("auc", "quality_spearman"))
        exact_zero = all(v[m]["mean"] == 0 and v[m]["sd"] == 0 for v in ev.values() for m in ("auc", "quality_spearman"))
        claim(f"fact_used:{ab}",
              f"Dropping '{ab}' changes some tested scorer's honest-vs-malicious AUC or quality ranking by at least 0.01, "
              "with the same sign on every seed.",
              V(used), dict(per_scorer=ev, exactly_zero_everywhere=exact_zero),
              "|mean delta| >= 0.01 and same sign across seeds, for AUC or quality Spearman, in some scorer", "§5.7, §7.2")

    cand = {c: {n: dict(auc=d[c][n]["all"]["mean"], quality=d[c][n]["quality_spearman"]["mean"]) for n in SCORER_NAMES}
            for c in CANDIDATE_CFG}
    claim("deal_or_task_commitment_adds_nothing",
          "Recording the agreed price or taskHash on chain changes no scorer's AUC or quality ranking by 0.01 or more: an "
          "attacker who controls both signers writes consistent values at no cost.",
          V(all(abs(v[m]) < 0.01 for per in cand.values() for v in per.values() for m in ("auc", "quality"))), cand,
          "|mean delta| < 0.01 for every scorer and both metrics", "§4.3, spec-negotiation §4")

    sc = R["sybil_scaling"]["buyers"]["unbound"]
    ks = sorted(sc, key=int)
    dc = [sc[s]["distinct_counterparties"] for s in ks]
    gr = {n: [sc[s][n] for s in ks] for n in GRAPH}
    claim("dedupe_by_counterparty_is_not_sybil_resistant",
          "SPEC §7.6 dedupe by distinct counterparty: with a fixed number of fake orders, spreading them over more fake "
          "buyers moves the target into the top-k, while graph scorers' ranks stay outside it.",
          V(dc[0] > K and dc[-1] <= K and all(min(v) > K for v in gr.values())),
          dict(n_buyers=ks, distinct_counterparties_rank=dc, graph_ranks=gr,
               seller_side_top_k_occupancy=R["sybil_scaling"]["sellers"]),
          "rank > k with one fake buyer, <= k with the most, graph ranks always > k", "§7.6")
    return C


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", default="20261207")
    ap.add_argument("--out", default="results.json")
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    q = a.quick
    seeds = [f"{a.seed}:{i}" for i in range(2 if q else 5)]
    grid = [1, 2, 4, 8, 16, 32, 64, 128] if q else [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024]
    t0 = time.time()
    R = dict(meta=dict(
        seed=a.seed, quick=q, top_k=K, run_seeds=seeds, honest_market=market.HONEST, windows_sec=market.WINDOWS,
        unit_usd={u: dict(usd=v, source=s) for u, (v, s) in UNIT_USD.items()}, gas_multipliers=list(GAS_SWEEP),
        capital_apr=0.05, nesp_commit="9fadae7", grid=grid, scorers=list(SCORER_NAMES), versions=dict(
            python=sys.version.split()[0], numpy=np.__version__, networkx=__import__("networkx").__version__)))
    R["schema"] = {k: list(v) for k, v in facts.SCHEMA.items()}
    R["ablations"] = {ab.name: dict(drop_events=sorted(ab.drop_events), null_fields=[list(p) for p in ab.null_fields],
                                    drop_time=ab.drop_time, keep_candidates=sorted(ab.keep_candidates))
                      for ab in facts.ABLATIONS + facts.CANDIDATES}
    R["baseline_quality_spearman"] = baseline(seeds)
    log("baseline done")
    R["auc"], R["ablation_delta"], R["zero_escrow_forfeit"] = mixed(seeds)
    R["seed_sensitivity"] = seed_sensitivity(seeds[0])
    base = market.honest_market(seeds[0])
    R["attack_cost"] = {}
    for ab_name, attacks in ATTACK_ABLATIONS.items():
        ab = next(x for x in facts.ABLATIONS if x.name == ab_name)
        R["attack_cost"][ab_name] = {}
        for att in attacks:
            R["attack_cost"][ab_name][att] = search(base, seeds[0], att, ab, grid)
            log("attack cost", ab_name, att)
    R["sybil_scaling"] = sybil_scaling(seeds[0], [1, 2, 4, 8, 16, 32, 64, 128], [1, 2, 4, 8, 16, 32])
    R["griefing"] = griefing(seeds[0], [1, 2, 4, 8, 16, 32, 64, 128] if q else [1, 2, 4, 8, 16, 32, 64, 128, 256])
    R["exit_scam"] = {sd: exit_scams(sd, step_days=4 if q else 2) for sd in seeds[:1 if q else 3]}
    R["attack_cost_spread"] = {}
    for sd in seeds[1:1 if q else 3]:
        b = market.honest_market(sd)
        for att in ("wash_unbound", "attack_edges"):
            res = search(b, sd, att, facts.FULL, grid)
            R["attack_cost_spread"].setdefault(att, {})[sd] = {
                n: dict(x_star=v["x_star"], usd_central=v["spend"]["usd_by_gas_multiplier"]["1.0"]) for n, v in res.items()}
            log("attack cost spread", sd, att)
    R["claims"] = claims(R)
    with open(a.out, "w") as f:
        json.dump(R, f, indent=1, sort_keys=True, default=str)
        f.write("\n")
    log(f"wrote {a.out} in {time.time() - t0:.0f}s")
    for c in R["claims"]:
        print(f"{c['verdict']:>13}  {c['id']}")


if __name__ == "__main__":
    main()
