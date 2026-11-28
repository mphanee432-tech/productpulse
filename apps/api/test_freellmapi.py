
import os
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()

client = OpenAI(
    base_url=os.environ["LLM_BASE_URL"],
    api_key=os.environ["LLM_API_KEY"],
    timeout=30.0,
    max_retries=0,
)

response = client.chat.completions.with_raw_response.create(
    model=os.environ["LLM_MODEL"],
    messages=[
        {
            "role": "system",
            "content": "You are a SaaS product analyst."
        },
        {
            "role": "user",
            "content": "Suggest three metrics for investigating customer churn."
        }
    ],
    max_tokens=400,
)

completion = response.parse()

print("Response:")
print(completion.choices[0].message.content)

print("\nModel:", completion.model)
print("Routed via:", response.headers.get("x-routed-via"))
print("Finish reason:", completion.choices[0].finish_reason)
print("Token usage:", completion.usage)
