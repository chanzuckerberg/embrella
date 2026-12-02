"""Translate deposition service failures at the API boundary."""

import logging
from contextlib import contextmanager

from django.core.exceptions import PermissionDenied
from django.http import Http404
from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError

from .services.exceptions import DepositionUpstreamError, SubmissionValidationError

logger = logging.getLogger(__name__)


class DepositionGatewayError(APIException):
    status_code = status.HTTP_502_BAD_GATEWAY
    default_code = "deposition_upstream_error"


@contextmanager
def deposition_action_errors(operation, object_id, gateway_detail=None):
    try:
        yield
    except SubmissionValidationError as exc:
        raise ValidationError({"detail": exc.public_message}) from exc
    except DepositionUpstreamError as exc:
        # Use the curated message, not str(exc), so no raw exception text can reach the client.
        raise DepositionGatewayError(exc.public_message) from exc
    except (APIException, Http404, PermissionDenied):
        raise
    except Exception as exc:
        if gateway_detail is None:
            raise
        logger.exception("Deposition %s failed for object %s", operation, object_id)
        raise DepositionGatewayError(gateway_detail) from exc
