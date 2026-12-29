"""Request body parsing.

Every JSON endpoint expects one object ({...}). A body that is a list, a string or a number
is refused here with a clear 400, instead of crashing a view that calls request.data.get().
Lists inside the object (lineItems, splits, attachments, ...) are fine.
"""
from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser


class ObjectJSONParser(JSONParser):
    def parse(self, stream, media_type=None, parser_context=None):
        data = super().parse(stream, media_type, parser_context)
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise ParseError("Expected a JSON object.")
        return data
