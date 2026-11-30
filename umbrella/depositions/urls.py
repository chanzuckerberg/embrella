"""URLconf for the depositions (mounted at /depositions/)."""

from rest_framework.routers import DefaultRouter

from .views import (
    DatasetViewSet,
    DepositionSessionViewSet,
    DepositionViewSet,
    SubmissionsViewSet,
)

router = DefaultRouter()
router.register(r"v1/depositions", DepositionViewSet, basename="deposition")
router.register(r"v1/submissions", SubmissionsViewSet, basename="deposition-submissions")
router.register(r"v1/datasets", DatasetViewSet, basename="deposition-dataset")
router.register(r"v1/sessions", DepositionSessionViewSet, basename="deposition-session")

urlpatterns = router.urls
