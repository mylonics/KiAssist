"""Gemini API integration module."""

from google import genai
from google.genai import errors
from typing import Optional, Generator

from .ai.gemini import _DEFAULT_MODEL, resolve_model


class GeminiAPI:
    """Handle interactions with Google Gemini API."""
    
    def __init__(self, api_key: str):
        """Initialize Gemini API client.
        
        Args:
            api_key: Google Gemini API key
        """
        self.client = genai.Client(api_key=api_key)
    
    def send_message(self, message: str, model: str = _DEFAULT_MODEL) -> str:
        """Send a message to Gemini and get a response.
        
        Args:
            message: The message to send
            model: The model ID
            
        Returns:
            The response text from Gemini
            
        Raises:
            Exception: If the API call fails
        """
        # Map model name to full Gemini model ID
        model_id = resolve_model(model)
        
        try:
            response = self.client.models.generate_content(
                model=model_id,
                contents=message
            )
            return response.text
            
        except errors.APIError as e:
            raise Exception(f"Gemini API error: {str(e)}")
        except Exception as e:
            raise Exception(f"Unexpected error: {str(e)}")

    def send_message_stream(self, message: str, model: str = _DEFAULT_MODEL):
        """Send a message to Gemini and stream the response.
        
        Yields:
            Chunks of text as they arrive from Gemini
        """
        model_id = resolve_model(model)
        
        try:
            response = self.client.models.generate_content_stream(
                model=model_id,
                contents=message
            )
            for chunk in response:
                if chunk.text:
                    yield chunk.text
                    
        except errors.APIError as e:
            raise Exception(f"Gemini API error: {str(e)}")
        except Exception as e:
            raise Exception(f"Unexpected error: {str(e)}")
