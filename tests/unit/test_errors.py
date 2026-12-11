from gemdelegate.errors import (
    EXIT_ERROR,
    EXIT_NEEDS_HUMAN,
    EXIT_NETWORK,
    EXIT_PARTIAL,
    EXIT_RATE_LIMITED,
    EXIT_USAGE,
    GemdelegateError,
    exit_code_for,
)


def test_exit_code_mapping():
    assert exit_code_for("INVALID_INPUT") == EXIT_USAGE
    assert exit_code_for("PROXY_UNREACHABLE") == EXIT_NETWORK
    assert exit_code_for("PARTIAL_RESPONSE") == EXIT_PARTIAL
    assert exit_code_for("LOGIN_REQUIRED") == EXIT_NEEDS_HUMAN
    assert exit_code_for("VERIFICATION_REQUIRED") == EXIT_NEEDS_HUMAN
    assert exit_code_for("ACCOUNT_MISMATCH") == EXIT_NEEDS_HUMAN
    assert exit_code_for("TOS_REQUIRED") == EXIT_NEEDS_HUMAN
    assert exit_code_for("UNRECOGNIZED_CARD") == EXIT_NEEDS_HUMAN
    assert exit_code_for("PROFILE_HALTED") == EXIT_NEEDS_HUMAN
    assert exit_code_for("RATE_LIMITED") == EXIT_RATE_LIMITED
    assert exit_code_for("UNKNOWN_CODE") == EXIT_ERROR


def test_error_to_dict():
    err = GemdelegateError("ACCOUNT_MISMATCH", "wrong account", "run gmd login")
    assert err.exit_code == EXIT_NEEDS_HUMAN
    assert err.to_dict() == {
        "error": {"code": "ACCOUNT_MISMATCH", "message": "wrong account", "hint": "run gmd login"}
    }
