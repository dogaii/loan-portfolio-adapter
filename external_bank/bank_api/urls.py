from django.urls import path

from bank_api.views import upload, update, latest, data


urlpatterns = [
    path("upload", upload, name="bank-upload"),
    path("update", update, name="bank-update"),
    path("latest", latest, name="bank-latest"),
    path("data", data, name="bank-data"),
]