from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.authz import branches_for
from apps.accounts.permissions import requires
from apps.catalog.models import MenuItem
from apps.core.api import domain_errors, uuid_param

from .costing import item_economics
from .models import Recipe, RecipeLine
from .serializers import RecipeInputSerializer, RecipeSerializer, costing_payload
from .services import create_recipe_version


def _recipes_with_lines():
    return Recipe.objects.prefetch_related(
        Prefetch("lines", queryset=RecipeLine.objects.select_related(
            "ingredient").order_by("id"))
    )


class RecipeView(APIView):
    def get_permissions(self):
        if self.request.method == "POST":
            # Changing a recipe changes costs everywhere, so only organization-wide roles.
            return [requires("recipe.edit", org_wide=True)()]
        return [requires("recipe.view")()]

    def _menu_item(self, request, public_id):
        return get_object_or_404(
            MenuItem, public_id=public_id, organization_id=request.user.organization_id
        )

    def get(self, request, public_id):
        menu_item = self._menu_item(request, public_id)
        recipe = (
            _recipes_with_lines().filter(menu_item=menu_item).order_by("-version").first()
        )
        if recipe is None:
            raise NotFound("This menu item has no recipe yet.")
        data = dict(RecipeSerializer(recipe).data)
        data["costing"] = None

        branch_id = uuid_param(request, "branch")
        if branch_id:
            # Costs are shown only for branches where the user holds cost.view.
            # Any other branch simply gets no costing block.
            branch = branches_for(request.user, "cost.view").filter(
                public_id=branch_id).first()
            if branch is not None:
                economics = item_economics(menu_item, branch, recipe)
                data["costing"] = costing_payload(economics, branch)
        return Response(data)

    def post(self, request, public_id):
        menu_item = self._menu_item(request, public_id)
        serializer = RecipeInputSerializer(
            data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        with domain_errors():
            recipe = create_recipe_version(
                menu_item=menu_item,
                lines=[
                    {
                        "ingredient": line["ingredient"],
                        "quantity": line["quantity"],
                        "unit": line.get("unit"),
                        "waste_pct": line["waste_pct"],
                    }
                    for line in data["lines"]
                ],
                yield_portions=data["yield_portions"],
                notes=data["notes"],
                actor=request.user,
            )
        recipe = _recipes_with_lines().get(pk=recipe.pk)
        return Response(RecipeSerializer(recipe).data, status=status.HTTP_201_CREATED)
