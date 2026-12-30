"""Fail-fast detection for hard daily/billing quota exhaustion (e.g. Cloudflare code 4006)."""
from __future__ import annotations

from agentoodle.llm.ollama import _is_hard_quota_exhausted


def test_cloudflare_4006_detected():
    body = (
        '{"errors":[{"message":"AiError: you have used up your daily free allocation of 10,000 neurons, '
        'please upgrade to Cloudflare\'s Workers Paid plan","code":4006}],"success":false}'
    )
    assert _is_hard_quota_exhausted(429, body) is True


def test_transient_429_still_retries():
    assert _is_hard_quota_exhausted(429, '{"error":"rate limit exceeded, retry shortly"}') is False
    assert _is_hard_quota_exhausted(503, "daily free allocation") is False
    assert _is_hard_quota_exhausted(429, '{"error":{"code":"insufficient_quota"}}') is True
    assert _is_hard_quota_exhausted(429, 'You exceeded your current quota. Metric: GenerateRequestsPerMinutePerProjectPerModel') is False
    assert _is_hard_quota_exhausted(429, 'You exceeded your current quota. Metric: GenerateRequestsPerDayPerProjectPerModel') is True
