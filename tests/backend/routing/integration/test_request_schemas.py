"""Verify the intent and tool argument contracts used for request planning."""

import unittest

from jsonschema import Draft202012Validator

from tests.support.request_steps import intent
from xupon.conversation.requests.schemas import parse_intent
from xupon.conversation.routing.catalogue import tools_for, validate_call
from xupon.conversation.tools import ToolCall


class RequestSchemaTests(unittest.TestCase):
    """Validate structured intent entities and operation-specific tool fields."""

    def test_intent_entities_can_include_a_location_object_and_list(self):
        """Given a forecast request naming a city and two comparison locations,
        When intent understanding sends structured geographic entities,
        Then schema validation preserves their grounded values for policy planning.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        values = {
            "location": {"city": "Lisbon", "country": "Portugal"},
            "locations": [{"city": "Porto"}, {"city": "Faro"}],
        }
        result = parse_intent(
            "Compare the forecasts.",
            {**intent("Compare forecasts"), "entities": values},
        )
        self.assertEqual(result.entities, values)

    def test_calendar_schema_matches_operation_specific_fields(self):
        """Given a calendar proposal with fields that belong to another operation,
        When the catalogue validates the proposal,
        Then it rejects the incompatible fields and accepts a scoped read and write.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        (calendar,) = tools_for("tools.calendar")
        validator = Draft202012Validator(calendar.input_schema)
        day = "2035-01-08"
        read = {"acao": "consultar", "data": day, "escopo": "dia"}
        create = {"acao": "criar", "data": day, "titulo": "Museum"}
        for args in (read, create, {"acao": "remover", "data": day, "id": "fixture"}):
            validate_call(ToolCall(calendar.name, args), (calendar,))
        for args in (
            {**read, "titulo": "Holiday"},
            {**create, "escopo": "dia"},
            {"acao": "remover", "data": day, "titulo": "Museum", "escopo": "dia"},
        ):
            with self.subTest(args=args):
                self.assertFalse(validator.is_valid(args))
