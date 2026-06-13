from backend.app.caw import contract_policy, time_completion, transfer_policy, tx_count_completion


def test_transfer_policy_is_destination_scoped():
    policy = transfer_policy("yield-to-lp", "SETH", "SETH_USDC", "0xabc", "100")
    assert policy["type"] == "transfer"
    assert policy["rules"]["when"]["chain_in"] == ["SETH"]
    assert policy["rules"]["when"]["token_in"] == [{"chain_id": "SETH", "token_id": "SETH_USDC"}]
    assert policy["rules"]["when"]["destination_address_in"] == [{"chain_id": "SETH", "address": "0xabc"}]
    assert policy["rules"]["deny_if"]["amount_gt"] == "100"


def test_contract_policy_targets_every_contract():
    policy = contract_policy("uniswap", "SETH", ["0xAAA", "0xaaa", "0xBBB"])
    targets = policy["rules"]["when"]["target_in"]
    assert policy["type"] == "contract_call"
    assert targets == [
        {"chain_id": "SETH", "contract_addr": "0xaaa"},
        {"chain_id": "SETH", "contract_addr": "0xbbb"},
    ]
    assert policy["rules"]["deny_if"]["usage_limits"]["rolling_24h"]["tx_count_gt"] == 20


def test_time_completion_uses_seconds():
    assert time_completion(2) == [{"type": "time_elapsed", "threshold": "7200"}]



def test_tx_count_completion_allows_one_transaction():
    assert tx_count_completion(1) == [{"type": "tx_count", "threshold": "1"}]
