from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from apps.accounts.permissions import requires
from apps.accounts.scoping import scoped
from apps.core.api import domain_errors, uuid_param
from apps.core.pagination import StandardPagination

from . import services
from .models import WasteRecord
from .serializers import RecordWasteSerializer, ReviewWasteSerializer, WasteRecordSerializer


class WasteViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    lookup_field = "public_id"
    serializer_class = WasteRecordSerializer
    pagination_class = StandardPagination

    def get_permissions(self):
        if self.action == "create":
            return [requires("waste.record")()]
        # reviewing and listing are manager work
        return [requires("waste.approve")()]

    def get_queryset(self):
        queryset = scoped(
            WasteRecord.objects.select_related(
                "branch", "ingredient", "recorded_by", "reviewed_by"),
            self.request.user, "waste.approve",
        )
        branch = uuid_param(self.request, "branch")
        if branch:
            queryset = queryset.filter(branch__public_id=branch)
        if self.request.query_params.get("pending") == "true":
            queryset = queryset.filter(
                needs_review=True, reviewed_at__isnull=True)
        return queryset.order_by("-id")

    def create(self, request):
        serializer = RecordWasteSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            record = services.record_waste(
                branch=data["branch"], ingredient=data["ingredient"], quantity=data["quantity"],
                unit=data.get("unit"), reason=data["reason"], note=data["note"], actor=request.user,
            )
        return Response(
            WasteRecordSerializer(record, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"], url_path="review")
    def review(self, request, public_id=None):
        record = self.get_object()
        serializer = ReviewWasteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with domain_errors():
            reviewed = services.review_waste(
                record=record, actor=request.user, note=serializer.validated_data["note"]
            )
        return Response(WasteRecordSerializer(reviewed, context={"request": request}).data)
