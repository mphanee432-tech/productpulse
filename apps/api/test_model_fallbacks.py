
import argparse
import time
from pathlib import Path

from dotenv import dotenv_values
from langchain_openai import ChatOpenAI
from langchain_core.runnables import RunnableLambda

from openai import (
    APITimeoutError,
    APIConnectionError,
    RateLimitError,
    InternalServerError,
)

# ==================================================
# 1. LOAD CONFIGURATION
# ==================================================

config_path = Path(__file__).with_name(
    ".env.fallback.local"
)

if not config_path.exists():
    raise SystemExit(
        "Missing .env.fallback.local file"
    )

config = dotenv_values(config_path)

TIMEOUT = float(
    config.get("LLM_TIMEOUT_SECONDS") or "15"
)

MAX_TOKENS = int(
    config.get("LLM_MAX_TOKENS") or "1024"
)

if not 0 < TIMEOUT <= 60:
    raise SystemExit("Invalid timeout")

if not 0 < MAX_TOKENS <= 4096:
    raise SystemExit("Invalid token limit")

# ==================================================
# 2. COMMAND-LINE ARGUMENTS
# ==================================================

parser = argparse.ArgumentParser()

parser.add_argument(
    "--simulate-failures",
    type=int,
    default=0,
    choices=range(7),
    help="Simulate failures for the first N providers"
)

parser.add_argument(
    "--only",
    choices=[
        "groq",
        "nvidia",
        "mistral",
        "gemini",
        "zai",
        "openrouter",
    ],
    help="Test only one specific provider"
)

args = parser.parse_args()

# ==================================================
# 3. RETRYABLE EXCEPTIONS
# ==================================================

class SimulatedProviderError(Exception):
    pass


class InvalidResponseError(Exception):
    pass


RETRYABLE_ERRORS = (
    APITimeoutError,
    APIConnectionError,
    RateLimitError,
    InternalServerError,
    SimulatedProviderError,
    InvalidResponseError,
)

# ==================================================
# 4. PROVIDER PRIORITY CONFIGURATION
# ==================================================

PROVIDER_CONFIGS = [
    {
        "id": "groq",
        "name": "Groq",
        "prefix": "GROQ",
        "allowed_url":
            "https://api.groq.com/openai/v1",
    },
    {
        "id": "nvidia",
        "name": "NVIDIA NIM",
        "prefix": "NVIDIA",
        "allowed_url":
            "https://integrate.api.nvidia.com/v1",
    },
    {
        "id": "mistral",
        "name": "Mistral AI",
        "prefix": "MISTRAL",
        "allowed_url":
            "https://api.mistral.ai/openai/v1",
    },
    {
        "id": "gemini",
        "name": "Google Gemini",
        "prefix": "GEMINI",
        "allowed_url":
            "https://generativelanguage.googleapis.com"
            "/v1beta/openai",
    },
    {
        "id": "zai",
        "name": "Z.ai",
        "prefix": "ZAI",
        "allowed_url":
            "https://api.z.ai/api/paas/v4",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "prefix": "OPENROUTER",
        "allowed_url":
            "https://openrouter.ai/api/v1",
    },
]

# ==================================================
# 5. INITIALIZE PROVIDER MODELS
# ==================================================

def create_model(provider):
    prefix = provider["prefix"]
    name = provider["name"]

    api_key = (
        config.get(f"{prefix}_API_KEY") or ""
    ).strip()

    model_name = (
        config.get(f"{prefix}_MODEL") or ""
    ).strip()

    base_url = (
        config.get(f"{prefix}_BASE_URL") or ""
    ).strip()

    if not api_key or api_key.startswith("your_"):
        print(f"Skipping {name}: No API key")
        return None

    if not model_name:
        raise SystemExit(
            f"Missing model ID for {name}"
        )

    # Prevent API keys being sent to
    # unintended or unapproved endpoints.
    if (
        base_url.rstrip("/")
        != provider["allowed_url"].rstrip("/")
    ):
        raise SystemExit(
            f"Unapproved base URL for {name}"
        )

    # Prevent unrestricted paid OpenRouter routing.
    if provider["id"] == "openrouter":
        if not (
            model_name == "openrouter/free"
            or model_name.endswith(":free")
        ):
            raise SystemExit(
                "Only free OpenRouter models allowed"
            )

    # Restrict Z.ai to documented free text models.
    if provider["id"] == "zai":
        if model_name.lower() not in {
            "glm-4.7-flash",
            "glm-4.5-flash",
        }:
            raise SystemExit(
                "Z.ai model is not in the free allowlist"
            )

    return ChatOpenAI(
        api_key=api_key,
        base_url=base_url,
        model=model_name,
        timeout=TIMEOUT,
        max_retries=0,
        max_tokens=MAX_TOKENS,
        use_responses_api=False,
    )


# ==================================================
# 6. BUILD ACTIVE PROVIDER LIST
# ==================================================

providers = []

for provider in PROVIDER_CONFIGS:

    if args.only and provider["id"] != args.only:
        continue

    model = create_model(provider)

    if model is not None:
        providers.append((provider, model))

if not providers:
    raise SystemExit(
        "No API providers configured"
    )

if args.simulate_failures > len(providers):
    raise SystemExit(
        "Simulation count exceeds configured providers"
    )

# All-failure simulation makes no API calls.
# Live requests require manual free-tier confirmation.
if args.simulate_failures < len(providers):
    if (
        config.get("FREE_TIER_CONFIRMED", "")
        .strip().lower() != "true"
    ):
        raise SystemExit(
            "Verify provider free-tier eligibility "
            "and set FREE_TIER_CONFIRMED=true"
        )

# ==================================================
# 7. ATTEMPT TRACKING
# ==================================================

attempt_log = []


def create_attempt(provider, model, index):

    def attempt(prompt):

        name = provider["name"]
        prefix = provider["prefix"]

        requested_model = config.get(
            f"{prefix}_MODEL"
        )

        print(f"\nAttempting provider: {name}")
        print(f"Requested model: {requested_model}")

        start = time.perf_counter()

        record = {
            "provider": name,
            "requested_model": requested_model,
            "status": "pending",
        }

        try:

            # Controlled failure without API usage.
            if index < args.simulate_failures:
                raise SimulatedProviderError(
                    "Controlled provider failure"
                )

            # Actual provider API call.
            response = model.invoke(prompt)

            reported_model = (
                response.response_metadata.get(
                    "model_name", "Unknown"
                )
            )

            finish_reason = (
                response.response_metadata.get(
                    "finish_reason"
                )
            )

            usage = response.usage_metadata

            record["reported_model"] = reported_model
            record["usage"] = usage
            record["finish_reason"] = finish_reason

            print(f"Reported model: {reported_model}")
            print(f"Finish reason: {finish_reason}")
            print(f"Token usage: {usage}")

            # Do not route around a safety restriction.
            if (
                finish_reason == "content_filter"
                or response.additional_kwargs.get("refusal")
            ):
                raise RuntimeError(
                    "Provider safety restriction"
                )

            # Validate the exact test response before
            # considering the attempt successful.
            if (
                not isinstance(response.content, str)
                or response.content.strip() != "PULSE_OK"
                or finish_reason != "stop"
            ):
                raise InvalidResponseError(
                    "Unexpected or incomplete response"
                )

            record["status"] = "success"

            print(f"{name}: SUCCESS")

            return response

        except Exception as error:

            record["status"] = "failed"
            record["error"] = type(error).__name__

            status_code = getattr(
                error, "status_code", None
            )

            record["http_status"] = status_code

            print(
                f"{name} failed: "
                f"{type(error).__name__}"
            )

            if status_code is not None:
                print(f"HTTP status: {status_code}")

            # Never print raw exception payloads,
            # headers or API credentials.
            raise

        finally:

            duration = (
                time.perf_counter() - start
            )

            record["latency"] = duration
            attempt_log.append(record)

            print(f"Duration: {duration:.2f}s")

    return RunnableLambda(attempt)


# ==================================================
# 8. LANGCHAIN AUTOMATIC FALLBACK
# ==================================================

runnables = [
    create_attempt(provider, model, index)
    for index, (provider, model)
    in enumerate(providers)
]

if len(runnables) == 1:
    reliable_llm = runnables[0]
else:
    reliable_llm = runnables[0].with_fallbacks(
        runnables[1:],
        exceptions_to_handle=RETRYABLE_ERRORS,
    )

# ==================================================
# 9. EXECUTE TEST
# ==================================================

print("\n" + "=" * 65)
print("PRODUCTPULSE - MULTI-PROVIDER FALLBACK TEST")
print("=" * 65)

print("\nConfigured provider priority:")

for index, (provider, model) in enumerate(
    providers, start=1
):
    print(
        f"{index}. {provider['name']} "
        f"- {model.model_name}"
    )

print(
    f"\nSimulated failures: "
    f"{args.simulate_failures}"
)

start = time.perf_counter()
exit_code = 0

try:

    response = reliable_llm.invoke(
        "Reply with exactly PULSE_OK "
        "and nothing else."
    )

    print("\nFINAL RESPONSE:")
    print(response.content)
    print("\nRESULT: PASS")

except Exception as error:

    if (
        args.simulate_failures == len(providers)
        and isinstance(error, SimulatedProviderError)
    ):
        print(
            "\nRESULT: PASS - "
            "All-failure scenario handled correctly"
        )
    else:
        print("\nRESULT: FAIL")
        print(
            f"Error type: {type(error).__name__}"
        )
        exit_code = 1

finally:

    total_duration = (
        time.perf_counter() - start
    )

    print("\n" + "=" * 65)
    print("FINAL FALLBACK REPORT")
    print("=" * 65)

    for index, record in enumerate(
        attempt_log, start=1
    ):
        print(
            f"{index}. {record['provider']} | "
            f"{record['status'].upper()} | "
            f"{record['latency']:.2f}s"
        )

        if record.get("error"):
            print(
                f"   Error: {record['error']}"
            )

        if record.get("http_status"):
            print(
                f"   HTTP: {record['http_status']}"
            )

    successful_provider = next(
        (
            record["provider"]
            for record in attempt_log
            if record["status"] == "success"
        ),
        None
    )

    print(
        f"\nSuccessful provider: "
        f"{successful_provider or 'None'}"
    )

    print(
        f"Total provider attempts: "
        f"{len(attempt_log)}"
    )

    print(
        f"Total duration: "
        f"{total_duration:.2f}s"
    )

raise SystemExit(exit_code)
