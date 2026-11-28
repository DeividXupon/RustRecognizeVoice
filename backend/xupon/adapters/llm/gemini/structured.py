"""Request structured profile information from Gemini using only the current registration input."""
import json
from collections.abc import Mapping

import requests

from xupon.conversation.ports import AnswerError, JSONValue


def structured_reply(project: str | None, instruction: str, data: Mapping[str, JSONValue],
                     schema: Mapping[str, JSONValue]) -> dict[str, object]:
    """Request JSON matching the supplied schema and reject a response that cannot be decoded as an object."""
    from xupon.adapters.auth.google.credentials import get_google_auth
    from xupon.adapters.auth.google.project import resolve_project
    from xupon.adapters.llm.gemini.answers import MODEL, parse_response

    project = resolve_project(project)
    url = (f'https://aiplatform.googleapis.com/v1/projects/{project}/locations/global/'
           f'publishers/google/models/{MODEL}:generateContent')
    payload: dict[str, JSONValue] = {
        'systemInstruction': {'parts': [{'text': instruction}]},
        'contents': [{'role': 'user', 'parts': [{'text': json.dumps(dict(data), ensure_ascii=False)}]}],
        'generationConfig': {'responseMimeType': 'application/json', 'responseSchema': dict(schema),
                             'temperature': 0, 'maxOutputTokens': 256,
                             'thinkingConfig': {'thinkingLevel': 'MINIMAL'}},
    }
    with requests.post(url, json=payload, headers={
        'Authorization': 'Bearer ' + get_google_auth().access_token(), 'X-Goog-User-Project': project,
    }, timeout=(5, 20), allow_redirects=False) as response:
        response.raise_for_status()
        encoded, warning = parse_response(response.json())
        result: object = {} if warning else json.loads(encoded)
        if not isinstance(result, dict):
            raise AnswerError("Invalid structured response")
        return result
