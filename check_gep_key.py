"""Sanity-check your GEP key BEFORE pasting it into .env.

Run this right after `pip install -r requirements.txt` (it needs the same
openai/httpx packages that step installs) and before Step 3 fills in .env.

Usage:
    python check_gep_key.py <your-gep-api-key>
"""

import sys

try:
    from openai import OpenAI, APIConnectionError, APIStatusError, APITimeoutError
except ImportError:
    print("Missing dependency - run 'pip install -r requirements.txt' first (Step 2).")
    sys.exit(1)

BASE_URL = "https://openai.generative.engine.capgemini.com/v1"
MODEL = "openai.gpt-4o"  # the model this course settled on


def main():
    if len(sys.argv) != 2:
        print("Usage: python check_gep_key.py <your-gep-api-key>")
        sys.exit(1)

    api_key = sys.argv[1]
    print(f"Testing your key against {BASE_URL} with model {MODEL} ...")

    client = OpenAI(api_key=api_key, base_url=BASE_URL, timeout=30.0)
    try:
        response = client.chat.completions.create(
            model=MODEL,
            messages=[{"role": "user", "content": "Reply with exactly one word: OK"}],
            max_completion_tokens=10,
        )
        print(f"SUCCESS - gateway replied: {response.choices[0].message.content!r}")
        print("Your key works. Paste it into .env as GEP_API_KEY now.")
    except APITimeoutError:
        print("FAILED - request timed out. Check your network/VPN connection.")
        sys.exit(1)
    except APIConnectionError as exc:
        print(f"FAILED - could not reach the GEP gateway: {exc}")
        sys.exit(1)
    except APIStatusError as exc:
        print(f"FAILED - HTTP {exc.status_code}: {exc.response.text}")
        if exc.status_code == 401:
            print("This usually means the key is invalid, inactive, or past its 90-day rotation.")
        elif "model" in exc.response.text.lower():
            print(f"This might mean '{MODEL}' isn't available for your Studio/key - ask your")
            print("facilitator or platform team to confirm access before continuing.")
        sys.exit(1)


if __name__ == "__main__":
    main()
