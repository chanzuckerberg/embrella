"""Check the generated API documentation for custom deposition responses."""

from django.urls import include, path
from drf_spectacular.generators import SchemaGenerator


def test_deposition_action_contracts():
    schema = SchemaGenerator(patterns=[path("depositions/", include("depositions.urls"))]).get_schema(public=True)
    paths = schema["paths"]
    models = schema["components"]["schemas"]
    base = "/depositions/v1/"

    def operation(route, method):
        return paths[base + route][method]

    def response_model(op, status):
        ref = op["responses"][str(status)]["content"]["application/json"]["schema"]["$ref"]
        return models[ref.rsplit("/", 1)[-1]]

    start = operation("depositions/start/", "post")
    assert "requestBody" not in start
    assert "sample_type_requirements" in response_model(start, 201)["properties"]
    assert set(response_model(operation("depositions/", "get"), 200)["properties"]) == {"submissions", "total_count"}
    assert set(response_model(operation("submissions/counts/", "get"), 200)["properties"]) == {
        "all",
        "by_status",
        "deposition_count",
    }

    for action in ("submit", "push"):
        op = operation(f"datasets/{{id}}/{action}/", "post")
        assert "requestBody" not in op
        assert set(response_model(op, 202)["properties"]) == {"state", "dataset_status"}
        assert {"400", "502"} <= op["responses"].keys()

    cancel = operation("datasets/{id}/cancel-upload/", "post")
    body_ref = cancel["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    assert models[body_ref.rsplit("/", 1)[-1]]["required"] == ["job_id"]
    assert "202" in cancel["responses"]
    for action in ("reserve-ids", "reset-preparation"):
        assert "requestBody" not in operation(f"datasets/{{id}}/{action}/", "post")
    assert "sync_progress" in response_model(operation("datasets/{id}/job-status/", "get"), 200)["properties"]
    assert "logs" in response_model(operation("datasets/{id}/logs/", "get"), 200)["properties"]
    config = operation("datasets/{id}/config.yaml/", "get")["responses"]["200"]
    assert set(config["content"]) == {"application/x-yaml"}
    assert "Content-Disposition" in config["headers"]

    autofill = operation("sessions/{id}/auto-fill/", "post")
    assert "requestBody" not in autofill
    assert {"200", "400", "409", "502"} <= autofill["responses"].keys()
    upload = operation("sessions/{id}/subset-csv/", "post")
    # The whole body must be required, not just the field within it, so generated clients can't omit it.
    assert upload["requestBody"]["required"] is True
    body_ref = upload["requestBody"]["content"]["multipart/form-data"]["schema"]["$ref"]
    body = models[body_ref.rsplit("/", 1)[-1]]
    assert body["required"] == ["file"]
    assert body["properties"]["file"]["format"] == "binary"
    assert set(response_model(upload, 200)["properties"]) == {"subset_selection", "subset_filename"}
