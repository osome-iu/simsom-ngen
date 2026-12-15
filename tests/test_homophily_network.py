# Copyright © 2026 The Trustees of Indiana University and contributors.
# This work is licensed under the Creative Commons Attribution-NonCommercial 4.0 International License (CC BY-NC 4.0).
# You may use, share, and adapt this work for non-commercial purposes, subject to the terms of the license and appropriate attribution.
# See the LICENSE file in the root of this repository for the full license terms.
# https://creativecommons.org/licenses/by-nc/4.0/

"""Behavior and setup contracts for the homophily network generator."""

from __future__ import annotations

from itertools import chain, repeat
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

import networkx as nx
import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libs" / "simsom"))

from subcomponents.setup_db import DefaultSetupDbPlanner, _NetworkGenerationState  # noqa: E402


def generate_edges(profiles, *, network_randomness, user_ids=None):
    raw_profiles = np.asarray(profiles, dtype=np.float64)
    user_count = len(raw_profiles)
    if user_ids is None:
        user_ids = np.arange(1, user_count + 1)
    planner = DefaultSetupDbPlanner({}, {})
    with _NetworkGenerationState(
        user_count,
        track_follower_counts=False,
        profile_reader=lambda _user_type, _user_count: (user_ids, raw_profiles),
    ) as state:
        return list(planner._generate_network_with_clustering_hubs_homophily(
            source_user_type="normal",
            users_by_type={"normal": range(1, user_count + 1)},
            state=state,
            k_out=10,
            network_randomness=network_randomness,
        ))


class HomophilyNetworkAlgorithmTests(unittest.TestCase):
    def test_shifted_cosine_handles_positive_negative_orthogonal_and_zero(self):
        seed = nx.DiGraph()
        seed.add_nodes_from(range(12))
        seed.add_edges_from([(0, 1), (1, 2), (1, 3), (1, 4), (1, 5)])
        profiles = [[3.0, 0.0], [0.0, 0.0], [2.0, 0.0], [-4.0, 0.0], [0.0, 5.0]]
        profiles.extend([[0.0, 0.0]] * 7)

        with (
            patch("networkx.scale_free_graph", return_value=seed),
            patch("random.choice", side_effect=[0, 1]),
            patch("random.choices", side_effect=RuntimeError("weights captured")) as sample,
        ):
            with self.assertRaisesRegex(RuntimeError, "weights captured"):
                generate_edges(profiles, network_randomness=0)
        self.assertEqual(sample.call_args.args[0], [2, 3, 4, 5])
        np.testing.assert_allclose(sample.call_args.kwargs["weights"], [2.0, 0.0, 1.0, 1.0])

    def test_exact_directed_edge_target_and_no_duplicate_or_self_links(self):
        profiles = np.tile([[1.0, 0.0], [0.0, 1.0], [-1.0, 0.0]], (10, 1))
        user_ids = np.arange(30, 0, -1)
        seed = nx.DiGraph((node, (node + 1) % 30) for node in range(30))
        state = random.getstate()
        try:
            random.seed(42)
            with patch("networkx.scale_free_graph", return_value=seed):
                edges = generate_edges(profiles, network_randomness=0.1, user_ids=user_ids)
        finally:
            random.setstate(state)

        self.assertEqual(len(edges), 300)
        self.assertEqual((edges[0].user_id, edges[0].friend_id), (30, 29))
        pairs = {(edge.user_id, edge.friend_id) for edge in edges}
        self.assertEqual(len(pairs), 300)
        self.assertTrue(all(1 <= source <= 30 and 1 <= target <= 30 and source != target
                            for source, target in pairs))

    def test_generation_continues_after_100000_rejected_proposals(self):
        seed = nx.complete_graph(11, create_using=nx.DiGraph)
        seed.remove_edge(0, 1)
        # Propose 100,000 self-links, then the one missing edge.
        nodes = chain(repeat(0, 2 * 100_000), (0, 1))

        with (
            patch("networkx.scale_free_graph", return_value=seed),
            patch("random.choice", new=lambda _nodes: next(nodes)),
        ):
            edges = generate_edges(np.ones((11, 1)), network_randomness=1.0)

        self.assertEqual(len(edges), 110)
        self.assertIn((1, 2), {(edge.user_id, edge.friend_id) for edge in edges})


if __name__ == "__main__":
    unittest.main()
