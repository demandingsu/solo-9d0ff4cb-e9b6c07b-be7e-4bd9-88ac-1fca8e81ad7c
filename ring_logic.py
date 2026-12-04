"""Exhaustive ring analysis for candidate sherd seams.

Domain model
------------
* A fragment is a piece of pottery.
* A seam is a directed candidate joint: ``left_id -> right_id``.  A seam may be
  a plain candidate, excluded after a failed dry fit, or glued.
* A ring is a directed simple cycle over all fragments.  Every fragment appears
  exactly once, and every consecutive pair (including the closing pair) must
  have a usable seam.  Every glued seam must be part of every ring.

The analysis enumerates all such rings.  A seam is *supported* when at least one
ring uses it, and *safe to glue* when **every** ring uses it.  There are at most
10 fragments, so exhaustive counting is feasible.

Two counting strategies share the same result:

* When nothing is glued, a subset DP (``O(2^n * n^2)``) counts rings and
  per-seam usage, even for a fully connected 10-fragment graph.
* When seams are glued, those forced edges prune the search, so a DFS enumerates
  rings directly (worst case about ``(n-2)!`` with one forced edge).

Example rings are collected by a bounded DFS that stops after ``sample_limit``
hits.  It only runs when the count is positive, so it cannot blow up on a graph
with no rings.
"""

from __future__ import annotations

from typing import Any, Iterable


def analyze(
    fragments: Iterable[dict[str, Any]],
    seams: Iterable[dict[str, Any]],
    sample_limit: int = 12,
) -> dict[str, Any]:
    """Return exhaustive ring statistics.

    ``fragments`` need ``id`` and ``label``; ``seams`` need ``id``, ``left_id``,
    ``right_id`` and ``status`` (``candidate``, ``excluded`` or ``glued``).

    Result keys:

    ``total``
        Number of distinct directed rings.
    ``usage``
        Mapping seam id -> number of rings using that seam (excluded seams 0).
    ``supported_ids``
        Seam ids used by at least one ring.
    ``safe_ids``
        Seam ids used by every ring.  Empty when no ring exists.
    ``glued_ids``
        Ids of glued seams (all of which occur in every ring when a ring exists).
    ``samples``
        Up to ``sample_limit`` rings: ``{"fragments": [...], "seams": [...]}``,
        with the starting fragment repeated at the end.
    ``fragment_count``
        Number of fragments considered.
    """

    fragment_ids = sorted(int(f["id"]) for f in fragments)
    id_set = set(fragment_ids)
    n = len(fragment_ids)
    index = {fid: i for i, fid in enumerate(fragment_ids)}

    usage: dict[int, int] = {int(s["id"]): 0 for s in seams}
    glued_ids: set[int] = set()

    # Directed usable edges, keyed by (from_index, to_index) -> seam id.
    edge_seam: dict[tuple[int, int], int] = {}
    successors: dict[int, list[tuple[int, int]]] = {i: [] for i in range(n)}
    forced_next: dict[int, tuple[int, int]] = {}
    forced_prev: dict[int, int] = {}
    impossible = False

    for seam in seams:
        sid = int(seam["id"])
        if seam["status"] == "excluded":
            continue
        left = int(seam["left_id"])
        right = int(seam["right_id"])
        valid = left in id_set and right in id_set and left != right
        if seam["status"] == "glued":
            glued_ids.add(sid)
            if not valid:
                impossible = True
                continue
            # A ring visits every fragment once, so at most one glued edge may
            # leave a fragment and at most one may enter it.
            if index[left] in forced_next or index[right] in forced_prev:
                impossible = True
                continue
            forced_next[index[left]] = (index[right], sid)
            forced_prev[index[right]] = index[left]
        if not valid:
            continue
        edge_seam[(index[left], index[right])] = sid
        successors[index[left]].append((index[right], sid))

    for fid in successors:
        successors[fid].sort()

    def empty_result() -> dict[str, Any]:
        return {
            "total": 0,
            "usage": usage,
            "supported_ids": [],
            "safe_ids": [],
            "glued_ids": sorted(glued_ids),
            "samples": [],
            "fragment_count": n,
        }

    if n < 2 or impossible or len(forced_next) > n:
        return empty_result()

    forced_cycle = _forced_edges_have_short_cycle(n, forced_next)
    if forced_cycle:
        return empty_result()

    total = 0
    samples: list[dict[str, list[int]]] = []
    if not forced_next:
        total = _count_with_dp(n, successors, edge_seam, usage)
        if total > 0:
            samples = _sample_rings(n, 0, successors, {}, fragment_ids, sample_limit)
    else:
        total, counted_usage, samples = _count_with_dfs(
            n, 0, successors, forced_next, fragment_ids, sample_limit
        )
        for sid, count in counted_usage.items():
            usage[sid] = usage.get(sid, 0) + count

    supported_ids = sorted(sid for sid, count in usage.items() if count > 0)
    safe_ids = (
        sorted(sid for sid, count in usage.items() if count == total)
        if total > 0
        else []
    )
    return {
        "total": total,
        "usage": usage,
        "supported_ids": supported_ids,
        "safe_ids": safe_ids,
        "glued_ids": sorted(glued_ids),
        "samples": samples,
        "fragment_count": n,
    }


def _forced_edges_have_short_cycle(
    n: int, forced_next: dict[int, tuple[int, int]]
) -> bool:
    """True when forced edges close a cycle shorter than the full ring.

    Such a forced sub-cycle can never coexist with the remaining fragments, so
    no full ring exists.  A cycle of length ``n`` is fine: it is the ring
    itself, and the DP/DFS will report it normally.
    """

    if not forced_next:
        return False
    for start in forced_next:
        seen: set[int] = set()
        cur = start
        while cur in forced_next:
            if cur in seen:
                return len(seen) != n
            seen.add(cur)
            cur = forced_next[cur][0]
    return False


def _count_with_dp(
    n: int,
    successors: dict[int, list[tuple[int, int]]],
    edge_seam: dict[tuple[int, int], int],
    usage: dict[int, int],
) -> int:
    """Count directed rings (start fixed at fragment 0) and per-seam usage.

    Rings are paths ``0 -> ... -> 0`` over every fragment.  For an edge
    ``u -> v`` (``v != 0``) the ring splits into a prefix ``0..u`` and a suffix
    ``v..0`` over complementary node sets, so both a forward and a reversed
    subset DP are used.
    """

    all_mask = (1 << n) - 1
    forward = [[0] * n for _ in range(1 << n)]
    forward[1][0] = 1
    # Reversed graph, so reversed[mask][v] counts paths 0 -> v visiting mask,
    # i.e. forward paths v -> ... -> 0.
    reversed_edges = [[] for _ in range(n)]
    for u in range(n):
        for v, _sid in successors[u]:
            reversed_edges[v].append(u)
    backward = [[0] * n for _ in range(1 << n)]
    backward[1][0] = 1

    for mask in range(1, 1 << n):
        if not mask & 1:
            continue
        row = forward[mask]
        for u in range(n):
            count = row[u]
            if not count:
                continue
            for v, _sid in successors[u]:
                if not mask & (1 << v):
                    forward[mask | (1 << v)][v] += count
        brow = backward[mask]
        for u in range(n):
            count = brow[u]
            if not count:
                continue
            for v in reversed_edges[u]:
                if not mask & (1 << v):
                    backward[mask | (1 << v)][v] += count

    total = 0
    for u in range(n):
        closing = edge_seam.get((u, 0))
        if closing is not None and forward[all_mask][u]:
            total += forward[all_mask][u]
            usage[closing] = usage.get(closing, 0) + forward[all_mask][u]

    for u in range(n):
        for v, sid in successors[u]:
            if v == 0:
                continue  # closing edges were handled above
            count = 0
            # Prefix set must contain 0 and u, must exclude v.
            for mask in range(1 << n):
                if not (mask & 1) or not (mask & (1 << u)) or (mask & (1 << v)):
                    continue
                prefix = forward[mask][u]
                if not prefix:
                    continue
                rest = all_mask ^ mask
                suffix = backward[rest | 1][v]
                if suffix:
                    count += prefix * suffix
            usage[sid] = usage.get(sid, 0) + count

    return total


def _count_with_dfs(
    n: int,
    start: int,
    successors: dict[int, list[tuple[int, int]]],
    forced_next: dict[int, tuple[int, int]],
    fragment_ids: list[int],
    sample_limit: int,
) -> tuple[int, dict[int, int], list[dict[str, list[int]]]]:
    """Enumerate rings that respect the glued edges, counting and sampling."""

    usage: dict[int, int] = {}
    samples: list[dict[str, list[int]]] = []
    visited = [False] * n
    visited[start] = True
    path_vertices = [start]
    path_edges: list[int] = []
    total = 0
    mandatory_total = len(forced_next)

    def record(closing_sid: int) -> None:
        nonlocal total
        total += 1
        for sid in path_edges:
            usage[sid] = usage.get(sid, 0) + 1
        usage[closing_sid] = usage.get(closing_sid, 0) + 1
        if len(samples) < sample_limit:
            samples.append(
                {
                    "fragments": [fragment_ids[i] for i in path_vertices]
                    + [fragment_ids[start]],
                    "seams": list(path_edges) + [closing_sid],
                }
            )

    def dfs(current: int, depth: int, used_mandatory: int) -> None:
        if depth == n - 1:
            closing = next(
                (sid for target, sid in successors[current] if target == start), None
            )
            if closing is None:
                return
            close_mandatory = 0
            if current in forced_next:
                target, forced_sid = forced_next[current]
                if target != start or forced_sid != closing:
                    return
                close_mandatory = 1
            if used_mandatory + close_mandatory != mandatory_total:
                return
            record(closing)
            return

        forced = forced_next.get(current)
        if forced is not None:
            target, sid = forced
            if visited[target]:
                return
            visited[target] = True
            path_vertices.append(target)
            path_edges.append(sid)
            dfs(target, depth + 1, used_mandatory + 1)
            path_edges.pop()
            path_vertices.pop()
            visited[target] = False
            return

        for target, sid in successors[current]:
            if visited[target]:
                continue
            visited[target] = True
            path_vertices.append(target)
            path_edges.append(sid)
            dfs(target, depth + 1, used_mandatory)
            path_edges.pop()
            path_vertices.pop()
            visited[target] = False

    dfs(start, 0, 0)
    return total, usage, samples


def _sample_rings(
    n: int,
    start: int,
    successors: dict[int, list[tuple[int, int]]],
    forced_next: dict[int, tuple[int, int]],
    fragment_ids: list[int],
    sample_limit: int,
) -> list[dict[str, list[int]]]:
    """Collect up to ``sample_limit`` example rings without counting."""

    samples: list[dict[str, list[int]]] = []
    visited = [False] * n
    visited[start] = True
    path_vertices = [start]
    path_edges: list[int] = []
    stop = False

    def dfs(current: int, depth: int) -> None:
        nonlocal stop
        if stop:
            return
        if depth == n - 1:
            closing = next(
                (sid for target, sid in successors[current] if target == start), None
            )
            if closing is not None:
                samples.append(
                    {
                        "fragments": [fragment_ids[i] for i in path_vertices]
                        + [fragment_ids[start]],
                        "seams": list(path_edges) + [closing],
                    }
                )
                if len(samples) >= sample_limit:
                    stop = True
            return

        forced = forced_next.get(current)
        if forced is not None:
            target, sid = forced
            if visited[target]:
                return
            visited[target] = True
            path_vertices.append(target)
            path_edges.append(sid)
            dfs(target, depth + 1)
            path_edges.pop()
            path_vertices.pop()
            visited[target] = False
            return

        for target, sid in successors[current]:
            if visited[target]:
                continue
            visited[target] = True
            path_vertices.append(target)
            path_edges.append(sid)
            dfs(target, depth + 1)
            path_edges.pop()
            path_vertices.pop()
            visited[target] = False

    dfs(start, 0)
    return samples
