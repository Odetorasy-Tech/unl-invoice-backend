from django.urls import include, path

urlpatterns = [
    path("api/", include("api.urls")),
]

handler404 = "api.lib.errors.handler404"
handler500 = "api.lib.errors.handler500"
