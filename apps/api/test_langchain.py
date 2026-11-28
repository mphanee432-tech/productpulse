
import os

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

load_dotenv()

llm = ChatOpenAI(
    base_url=os.environ["LLM_BASE_URL"],
    api_key=os.environ["LLM_API_KEY"],
    model=os.environ["LLM_MODEL"],
    temperature=0,
    timeout=60,
    max_retries=0
)

response = llm.invoke(
    "Identify three possible causes of low feature adoption in a SaaS product."
)

print("\nResponse:")
print(response.content)

print("\nResponse metadata:")
print(response.response_metadata)

print("\nToken usage:")
print(response.usage_metadata)
