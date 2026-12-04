from django.urls import path

from .views import RecipeView

urlpatterns = [
    path("menu-items/<uuid:public_id>/recipe/",
         RecipeView.as_view(), name="menu-item-recipe"),
]
