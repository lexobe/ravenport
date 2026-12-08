"""Checks the encoded schema against its sources, the generator against the NESP state machine,
and the scorers against their primary-source definitions.

Run: .venv/bin/python -m unittest test_facts -v
"""

import os
import random
import re
import subprocess
import sys
import unittest
from pathlib import Path

import networkx as nx
import numpy as np

import facts
import market
import scorers

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
NESP_REPO = Path(os.environ.get("NESP_REPO", "/home/lexobe/workspaces/nesp"))
NESP_COMMIT = "9fadae7"


def declared_events(text: str) -> dict[str, str]:
    return {facts.normalize_signature(m).split("(")[0]: facts.normalize_signature(m)
            for m in re.findall(r"event\s+\w+\s*\([^;]*?\);", text, re.S)}


def nesp_interface() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(NESP_REPO), "show", f"{NESP_COMMIT}:CONTRACTS/interfaces/INESPEvents.sol"],
                              capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


class Schema(unittest.TestCase):
    def test_ravenport_events_match_spec_and_contract(self):
        spec = declared_events((REPO / "SPEC.md").read_text())
        sol = declared_events((REPO / "src" / "Ravenport.sol").read_text())
        for name, sig in facts.RAVENPORT_EVENTS.items():
            self.assertEqual(spec[name], sig, f"SPEC.md §5.7 {name}")
            self.assertEqual(sol[name], sig, f"src/Ravenport.sol {name}")

    def test_nesp_events_match_interface_at_commit(self):
        text = nesp_interface()
        if text is None:
            self.skipTest(f"NESP repo not readable at {NESP_REPO}")
        nesp = declared_events(text)
        for name, sig in facts.NESP_EVENTS.items():
            self.assertEqual(nesp[name], sig, name)
        per_order = {n for n, s in nesp.items() if "orderId" in facts.fields(s)}
        self.assertEqual(per_order - set(facts.NESP_EVENTS), set(), "an order event is missing from the schema")

    def test_nesp_deposit_actor_fields_at_commit(self):
        """EscrowDeposited.via is always address(0), and from is msg.sender (the Ravenport proxy inside placeOrder)."""
        try:
            core = subprocess.run(["git", "-C", str(NESP_REPO), "show", f"{NESP_COMMIT}:CONTRACTS/core/NESPCore.sol"],
                                  capture_output=True, text=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest(f"NESP repo not readable at {NESP_REPO}")
        calls = [tuple(a.strip() for a in c.split(",")[2:]) for c in re.findall(r"_depositEscrow\((orderId, amount, [^;]+)\);", core)]
        self.assertEqual(len(calls), 3)
        self.assertEqual(set(calls), {("msg.sender", "address(0)")})

    def test_spec_7_2_lists_only_encoded_events(self):
        spec = (REPO / "SPEC.md").read_text()
        table = spec[spec.index("### 7.2"):spec.index("### 7.3")]
        named = set(re.findall(r"`(\w+)`", table)) & {n for n in re.findall(r"`([A-Z]\w+)`", table)}
        self.assertTrue(named, "no events found in §7.2")
        self.assertEqual(named - set(facts.NESP_EVENTS), set())


# NESPCore 9fadae7: state required before each event, and the state after it.
TRANSITIONS = {
    "Accepted": ({"Initialized"}, "Executing"),
    "ReadyMarked": ({"Executing"}, "Reviewing"),
    "DisputeRaised": ({"Executing", "Reviewing"}, "Disputing"),
    "AmountSettled": ({"Disputing"}, "Disputing"),
    "Settled": ({"Executing", "Reviewing", "Disputing"}, "Settled"),
    "Forfeited": ({"Disputing"}, "Forfeited"),
    "Cancelled": ({"Initialized", "Executing", "Reviewing"}, "Cancelled"),
    "DueExtended": ({"Executing"}, "Executing"),
}


def stress_world(seed=3):
    w = market.honest_market(seed, n_exit_scam=2, n_agent_sale=2, n_buyers=120, n_sellers=30)
    rng = random.Random(seed)
    for mode in ("same_owner", "distinct_owner", "unbound", "zero_escrow"):
        market.wash(w, rng, 20, 3, mode)
    market.ring(w, rng, 30, 4)
    market.attack_edges(w, rng, 6, m=20)
    victim = next(s for s in w.sellers if s.kind == "honest")
    market.grief(w, rng, victim, 5, "forfeit")
    market.grief(w, rng, victim, 5, "refund_extortion")
    market.zero_escrow_forfeits(w, rng, 5)
    return w


class Generator(unittest.TestCase):
    def test_every_order_follows_the_nesp_state_machine(self):
        logs = stress_world().chain.finalize()
        state, o, seen = {}, {}, set()
        for lg in logs:
            oid, a, t = lg.args.get("orderId"), lg.args, lg.ts
            if lg.event == "OrderCreated":
                state[oid] = "Initialized"
                o[oid] = dict(client=a["client"], contractor=a["contractor"], due=a["dueSec"], rev=a["revSec"], dis=a["disSec"])
                self.assertNotEqual(a["client"], a["contractor"])  # ErrSelfDealing
                continue
            if lg.event == "OrderPlaced":
                self.assertIn(oid, state)  # NESP emits first inside placeOrder
                seen.add(oid)
                continue
            if lg.event not in TRANSITIONS:
                continue
            before, after = TRANSITIONS[lg.event]
            st, x, msg = state[oid], o[oid], f"{lg.event} on order {oid}"
            self.assertIn(st, before, msg)
            # time guards of NESPCore
            if lg.event == "Accepted":
                x["start"] = t
            elif lg.event == "ReadyMarked":
                self.assertLess(t, x["start"] + x["due"], msg)
                x["ready"] = t
            elif lg.event == "DueExtended":
                x["due"] = a["newDueSec"]
            elif lg.event == "DisputeRaised":
                self.assertIn(a["by"], (x["client"], x["contractor"]), msg)
                if st == "Executing":
                    self.assertLess(t, x["start"] + x["due"], msg)
                else:
                    self.assertLess(t, x["ready"] + x["rev"], msg)
                x["disputed"] = t
            elif lg.event == "Settled":
                if a["actor"] == 1:
                    self.assertEqual(st, "Reviewing", msg)
                    self.assertGreaterEqual(t, x["ready"] + x["rev"], msg)
                elif a["actor"] == 0 and st == "Reviewing":
                    self.assertLess(t, x["ready"] + x["rev"], msg)
                elif a["actor"] == 2:
                    self.assertLess(t, x["disputed"] + x["dis"], msg)
            elif lg.event == "Forfeited":
                self.assertGreaterEqual(t, x["disputed"] + x["dis"], msg)
            elif lg.event == "Cancelled":
                if st == "Executing" and a["cancelledBy"] == x["client"]:
                    self.assertGreaterEqual(t, x["start"] + x["due"], msg)
                if st == "Reviewing":
                    self.assertEqual(a["cancelledBy"], x["contractor"], msg)
                    self.assertLess(t, x["ready"] + x["rev"], msg)
            state[oid] = after
        self.assertEqual(seen, set(state))

    def test_logs_are_deterministic_across_hash_seeds(self):
        code = ("import hashlib, test_facts; "
                "print(hashlib.sha256(repr(test_facts.stress_world().chain.finalize()).encode()).hexdigest())")
        outs = {subprocess.run([sys.executable, "-c", code], cwd=HERE, capture_output=True, text=True, check=True,
                               env={**os.environ, "PYTHONHASHSEED": h}).stdout for h in ("1", "2")}
        self.assertEqual(len(outs), 1)

    def test_indexer_reads_zero_amount_forfeits(self):
        w = market.honest_market(4, n_buyers=40, n_sellers=10)
        att = market.zero_escrow_forfeits(w, random.Random(1), 7)
        orders = facts.index(w.chain.finalize())
        mine = [o for o in orders.values() if o.contractor_agent == att.targets[0]]
        self.assertEqual([(o.outcome, o.escrow, o.dispute_by) for o in mine], [("forfeited", 0, "contractor")] * 7)


class Scorers(unittest.TestCase):
    def random_rows(self, rng, n_nodes=12, n_rows=60):
        nodes = [f"n{i}" for i in range(n_nodes)]
        rows = []
        for _ in range(n_rows):
            b, s = rng.sample(nodes, 2)
            rows.append(scorers.Row(b, s, rng.choice((1.0, 1.0, -1.0)), rng.choice((1.0, 0.0, -1.0)), rng.uniform(1, 100), 1.0))
        return nodes, rows

    def test_eigentrust_is_the_fixed_point_of_eq5(self):
        rng = random.Random(7)
        for _ in range(20):
            nodes, rows = self.random_rows(rng)
            seeds = nodes[:2]
            t = scorers.eigentrust(rows, seeds=seeds, alpha=0.15)
            names = sorted(t)
            ix = {n: i for i, n in enumerate(names)}
            m = np.zeros((len(names),) * 2)
            for (i, j), v in scorers._graph(rows, signed=True).items():
                m[ix[i], ix[j]] += v
            m = np.maximum(m, 0)
            p = np.array([1 / len(seeds) if n in seeds else 0 for n in names])
            rs = m.sum(1)
            c = np.array([m[i] / rs[i] if rs[i] > 0 else p for i in range(len(names))])
            exact = np.linalg.solve(np.eye(len(names)) - 0.85 * c.T, 0.15 * p)
            self.assertTrue(np.allclose([t[n] for n in names], exact, atol=1e-9))

    def test_personalized_pagerank_matches_networkx(self):
        rng = random.Random(8)
        for _ in range(20):
            nodes, rows = self.random_rows(rng)
            seeds = nodes[:3]
            ours = scorers.personalized_pagerank(rows, seeds=seeds, alpha=0.15)
            g = nx.DiGraph()
            g.add_nodes_from(ours)
            for (i, j), v in scorers._graph(rows, signed=False).items():
                g.add_edge(i, j, weight=v)
            pers = {n: (1.0 if n in seeds else 0.0) for n in g}
            ref = nx.algorithms.link_analysis.pagerank_alg._pagerank_python(
                g, alpha=0.85, personalization=pers, dangling=pers, tol=1e-13, max_iter=1000)
            for n in ours:
                self.assertAlmostEqual(ours[n], ref[n], places=8)

    def test_maxflow_value_cannot_be_raised_by_sybils(self):
        """Cheng-Friedman sybil strategy: node i adds sybils and rewires only its own and their out-edges."""
        rng = random.Random(9)
        for _ in range(200):
            nodes, rows = self.random_rows(rng)
            seeds, i = nodes[:2], nodes[5]

            def edge(u, v, cap):  # one directed edge u -> v
                return scorers.Row(u, v, 1.0, 0.0, cap, 1.0)

            edges = [edge(u, v, c) for (u, v), c in scorers._graph(rows, signed=False).items()]
            before = scorers.maxflow(edges, seeds=seeds, sellers=[i])[i]
            sybils = [f"s{k}" for k in range(rng.randint(1, 6))]
            collective = [i, *sybils]
            rewired = [e for e in edges if e.buyer != i] + [
                edge(a, b, rng.uniform(1, 1e6)) for a in collective for b in collective + nodes if a != b and rng.random() < 0.5]
            after = scorers.maxflow(rewired, seeds=seeds, sellers=[i])[i]
            self.assertLessEqual(after, before + 1e-6)


if __name__ == "__main__":
    unittest.main()
