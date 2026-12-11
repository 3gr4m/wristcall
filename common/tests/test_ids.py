from wristcall_common import ids


def test_formats_and_uniqueness():
    calls = {ids.new_call_id() for _ in range(200)}
    assert len(calls) == 200 and all(ids.is_call_id(c) for c in calls)
    assert ids.is_server_id(ids.new_server_id()) and not ids.is_server_id("srv_x")
    assert ids.TOKEN_ID.fullmatch(ids.new_token_id())
    assert ids.SERVER_TOKEN.fullmatch(ids.new_server_token())
    assert ids.RESULT_TOKEN.fullmatch(ids.new_result_token())
    assert not ids.is_call_id(None) and not ids.is_call_id("c_" + "A" * 26)
