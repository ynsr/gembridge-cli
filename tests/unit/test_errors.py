from gemdelegate.errors import (
    EXIT_ERROR,
    EXIT_NETWORK,
    EXIT_PARTIAL,
    EXIT_USAGE,
    GemdelegateError,
    exit_code_for,
)


def test_exit_code_mapping():
    assert exit_code_for("MODEL_NOT_FOUND") == EXIT_ERROR
    assert exit_code_for("UI_SELECTOR_FAILED") == EXIT_ERROR
    assert exit_code_for("RESPONSE_TIMEOUT") == EXIT_ERROR
    assert exit_code_for("BROWSER_LAUNCH_FAILED") == EXIT_ERROR
    assert exit_code_for("INVALID_INPUT") == EXIT_USAGE
    assert exit_code_for("CONFIG_ERROR") == EXIT_USAGE
    assert exit_code_for("PROFILE_NOT_FOUND") == EXIT_USAGE
    assert exit_code_for("NO_PROFILE_AVAILABLE") == EXIT_USAGE
    assert exit_code_for("PROXY_UNREACHABLE") == EXIT_NETWORK
    assert exit_code_for("TIMEZONE_MISMATCH") == EXIT_NETWORK
    assert exit_code_for("TIMEZONE_CHECK_FAILED") == EXIT_NETWORK
    assert exit_code_for("LOGIN_REQUIRED") == EXIT_NETWORK
    assert exit_code_for("VERIFICATION_REQUIRED") == EXIT_NETWORK
    assert exit_code_for("PROFILE_BUSY") == EXIT_NETWORK
    assert exit_code_for("NETWORK_ERROR") == EXIT_NETWORK
    assert exit_code_for("PARTIAL_RESPONSE") == EXIT_PARTIAL
    assert exit_code_for("UNKNOWN_CODE") == EXIT_ERROR


def test_gemdelegate_error_envelope():
    err = GemdelegateError(
        "PROXY_UNREACHABLE",
        "SOCKS5 proxy 127.0.0.1:20170 refused connection",
        "Start your SOCKS5 proxy on localhost:20170 or pass --proxy",
    )
    assert err.exit_code == 3
    assert str(err) == "SOCKS5 proxy 127.0.0.1:20170 refused connection"
    assert err.to_dict() == {
        "error": {
            "code": "PROXY_UNREACHABLE",
            "message": "SOCKS5 proxy 127.0.0.1:20170 refused connection",
            "hint": "Start your SOCKS5 proxy on localhost:20170 or pass --proxy",
        }
    }
