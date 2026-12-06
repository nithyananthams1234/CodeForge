
import os
from dotenv import load_dotenv
from google import genai

load_dotenv()

API_KEY = os.getenv("GEMINI_API_KEY")
MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")

client = genai.Client(api_key=API_KEY) if API_KEY else None


def test_gemini_connection():
    if client is None:
        raise RuntimeError(
            "Gemini API key is missing. Check your backend .env file."
        )

    response = client.models.generate_content(
        model=MODEL_NAME,
        contents="Reply with exactly: CodeForge AI connection successful."
    )

    return {
        "model": MODEL_NAME,
        "response": response.text
    }
