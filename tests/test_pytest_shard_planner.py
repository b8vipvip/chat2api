from scripts.plan_pytest_shards import assign_test_files_to_shards


def test_assign_test_files_to_shards_is_lossless_and_deterministic():
    counts = {
        "tests/test_a.py": 20,
        "tests/test_b.py": 18,
        "tests/test_c.py": 15,
        "tests/test_d.py": 12,
        "tests/test_e.py": 9,
        "tests/test_f.py": 6,
        "tests/test_g.py": 4,
        "tests/test_h.py": 2,
    }

    shards, loads = assign_test_files_to_shards(counts, 4)
    repeated_shards, repeated_loads = assign_test_files_to_shards(counts, 4)

    flattened = [path for shard in shards for path in shard]
    assert sorted(flattened) == sorted(counts)
    assert len(flattened) == len(set(flattened))
    assert sum(loads) == sum(counts.values())
    assert shards == repeated_shards
    assert loads == repeated_loads
    assert max(loads) - min(loads) <= max(counts.values())


def test_assign_test_files_to_shards_rejects_invalid_inputs():
    import pytest

    with pytest.raises(ValueError, match="at least 1"):
        assign_test_files_to_shards({"tests/test_a.py": 1}, 0)
    with pytest.raises(ValueError, match="must not be empty"):
        assign_test_files_to_shards({}, 2)
    with pytest.raises(ValueError, match="at least one"):
        assign_test_files_to_shards({"tests/test_a.py": 0}, 2)
