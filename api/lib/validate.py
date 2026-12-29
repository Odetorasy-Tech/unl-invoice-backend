from rest_framework import serializers


def parse(serializer_class, data, **kwargs):
    """Validate request data and return the cleaned dict (raises ValidationError)."""
    s = serializer_class(data=data, **kwargs)
    s.is_valid(raise_exception=True)
    return s.validated_data


def currency_param(value):
    """A currency filter from the query string: NGN or USD, anything else means no filter."""
    v = (value or "").strip().upper()
    return v if v in ("NGN", "USD") else None


def int_param(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class Nullable:
    """Field factories matching zod: .nullish() = optional and nullable."""

    @staticmethod
    def str(**kw):
        return serializers.CharField(required=False, allow_null=True, allow_blank=True, **kw)

    @staticmethod
    def num(**kw):
        return serializers.FloatField(required=False, allow_null=True, **kw)

    @staticmethod
    def bool(**kw):
        return serializers.BooleanField(required=False, allow_null=True, **kw)

    @staticmethod
    def int(**kw):
        return serializers.IntegerField(required=False, allow_null=True, **kw)
