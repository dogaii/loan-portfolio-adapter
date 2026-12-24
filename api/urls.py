from django.urls import path
from .views import portfolios

urlpatterns = [
    path("portfolios", portfolios, name="portfolios"),
]