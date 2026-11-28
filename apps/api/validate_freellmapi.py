
import os
import time
import secrets
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict
from langchain_openai import ChatOpenAI
from langchain_core.tools import tool
from langchain_core.messages import HumanMessage, ToolMessage

# Load local configuration
load_dotenv(Path(__file__).with_name(".env"), override=True)

BASE_URL = os.environ["LLM_BASE_URL"]
API_KEY = os.environ["LLM_API_KEY"]
MODEL = os.getenv("LLM_MODEL", "auto")

# Prevent accidental calls to a deployed or paid gateway
if BASE_URL.rstrip("/") != "http://127.0.0.1:31415/v1":
    raise SystemExit("Unexpected gateway URL. Check your .env file.")

llm = ChatOpenAI(
    base_url=BASE_URL,
    api_key=API_KEY,
    model=MODEL,
    temperature=0,
    timeout=60,
    max_retries=0,
    use_responses_api=False,
)

results = {}


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def show_metadata(response):
    metadata = response.response_metadata
    print("Reported model:", metadata.get("model_name", "Unavailable"))
    print("Finish reason:", metadata.get("finish_reason", "Unavailable"))
    print("Token usage:", response.usage_metadata)


def check_completion(response):
    reason = response.response_metadata.get("finish_reason")
    check(reason == "stop", f"Unexpected finish reason: {reason}")


def run_test(name, function):
    print("\n" + "=" * 60)
    print(name)
    print("=" * 60)

    start = time.perf_counter()

    try:
        function()
        results[name] = True
        print("\nRESULT: PASS")
    except Exception as error:
        results[name] = False
        print("\nRESULT: FAIL")
        print("Error type:", type(error).__name__)
        if isinstance(error, RuntimeError):
            print("Details:", str(error).replace(API_KEY, "[REDACTED]"))
        status = getattr(error, "status_code", None)
        if status is not None:
            print("HTTP status:", status)

    print(f"Duration: {time.perf_counter() - start:.2f} seconds")


# ============================================
# TEST 1: BASIC INFERENCE
# ============================================

def test_inference():
    response = llm.invoke(
        "Reply with exactly PULSE_OK and nothing else."
    )

    print("Response:", response.content)
    show_metadata(response)

    check_completion(response)

    check(
        isinstance(response.content, str)
        and response.content.strip() == "PULSE_OK",
        "Model did not return the expected response."
    )


# ============================================
# TEST 2: TOOL CALLING
# ============================================

# Random value known only to the local tool.
# The model cannot know it before calling the tool.
verification_code = "PP-" + secrets.token_hex(4)


@tool
def get_customer_status(customer_id: str) -> str:
    """Retrieve the verification code of a synthetic customer."""

    if customer_id != "CUST-001":
        return "Customer not found"

    return verification_code


def test_tool_calling():
    messages = [
        HumanMessage(
            content=(
                "Use the get_customer_status tool for customer CUST-001. "
                "After receiving the tool result, return its verification "
                "code exactly, without any explanation."
            )
        )
    ]

    # First call: model must request a tool
    model_with_tools = llm.bind_tools(
        [get_customer_status],
        tool_choice="required"
    )

    response = model_with_tools.invoke(messages)
    show_metadata(response)

    check(
        len(response.tool_calls) == 1,
        "Expected exactly one valid tool call."
    )

    call = response.tool_calls[0]

    print("Requested tool:", call["name"])
    print("Arguments:", call["args"])

    check(
        call["name"] == "get_customer_status",
        "Incorrect tool selected."
    )

    check(
        call["args"] == {"customer_id": "CUST-001"},
        "Incorrect tool arguments."
    )

    check(bool(call.get("id")), "Missing tool call ID.")

    # Execute the actual local Python function
    tool_result = get_customer_status.invoke(call["args"])

    print("Tool executed successfully.")
    print("Tool result:", tool_result)

    # Return the tool result to the model
    messages.append(response)
    messages.append(
        ToolMessage(
            content=tool_result,
            tool_call_id=call["id"]
        )
    )

    # Second call: model must interpret the tool result
    final_response = llm.bind_tools(
        [get_customer_status]
    ).invoke(messages)

    print("Final response:", final_response.content)
    show_metadata(final_response)

    check_completion(final_response)

    check(
        isinstance(final_response.content, str)
        and final_response.content.strip() == verification_code,
        "Model did not correctly return the actual tool result."
    )


# ============================================
# TEST 3: STRUCTURED OUTPUT
# ============================================

class CustomerFeedback(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    category: Literal["bug", "feature_request", "complaint"]
    sentiment: Literal["positive", "neutral", "negative"]
    priority: Literal["low", "medium", "high"]
    summary: str


def test_structured_output():
    structured_llm = llm.with_structured_output(
        CustomerFeedback,
        method="json_schema",
        strict=True,
        include_raw=True
    )

    response = structured_llm.invoke(
        """
        Classify the following synthetic customer feedback:

        "The application crashes every time I try to export
        a report. This is blocking my daily work."

        Classify it as a bug, with negative sentiment and
        high priority. Provide a short non-empty summary.
        """
    )

    show_metadata(response["raw"])
    check_completion(response["raw"])

    check(
        response["parsing_error"] is None,
        "Structured output parsing failed."
    )

    parsed = response["parsed"]

    check(
        isinstance(parsed, CustomerFeedback),
        "Response does not match the Pydantic schema."
    )

    check(parsed.category == "bug", "Incorrect category.")
    check(parsed.sentiment == "negative", "Incorrect sentiment.")
    check(parsed.priority == "high", "Incorrect priority.")
    check(bool(parsed.summary.strip()), "Summary is empty.")

    print("\nValidated structured output:")
    print(parsed.model_dump_json(indent=2))


# ============================================
# EXECUTE ALL TESTS
# ============================================

print("PRODUCTPULSE AI - LLM VALIDATION")
print("Gateway:", BASE_URL)
print("Requested model:", MODEL)

run_test("TEST 1 - INFERENCE", test_inference)
run_test("TEST 2 - TOOL CALLING", test_tool_calling)
run_test("TEST 3 - STRUCTURED OUTPUT", test_structured_output)

print("\n" + "=" * 60)
print("FINAL VALIDATION REPORT")
print("=" * 60)

for name, passed in results.items():
    print(f"{name}: {'PASS' if passed else 'FAIL'}")

passed_count = sum(results.values())

print(f"\nTests passed: {passed_count}/{len(results)}")

if all(results.values()):
    print("All initial LLM compatibility checks passed.")
else:
    print("Further investigation is required.")

raise SystemExit(0 if all(results.values()) else 1)
