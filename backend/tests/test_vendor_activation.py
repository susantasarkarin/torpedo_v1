from vendor_activation import activation_problem

OK = {"status": "Active", "completeRD": ["https://a.example/c?rid=1"], "terminateRD": ["https://a.example/t"],
      "quotaFullRD": ["https://a.example/q"]}


def test_complete_vendor_can_be_active():
    assert activation_problem(OK) is None


def test_missing_link_blocks_active_only():
    v = {**OK, "quotaFullRD": []}
    assert "Quota Full" in activation_problem(v)
    assert activation_problem({**v, "status": "Inactive"}) is None


def test_http_link_blocks():
    assert "https" in activation_problem({**OK, "terminateRD": ["http://a.example/t"]})


def test_legacy_quota_field_counts():
    v = {k: x for k, x in OK.items() if k != "quotaFullRD"}
    assert activation_problem({**v, "quotaRD": "https://a.example/q"}) is None
