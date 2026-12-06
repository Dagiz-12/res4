from django.conf import settings
from django.contrib.auth import authenticate
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import LoginSerializer, UserSerializer
from .throttles import LoginIPThrottle, LoginUsernameThrottle
from .tokens import TokenError, revoke_refresh_token, rotate_refresh_token, start_session
from rest_framework.throttling import ScopedRateThrottle

from apps.audit import services as audit
from .models import User


def _client_info(request):
    return request.META.get("HTTP_USER_AGENT", "")[:255], request.META.get("REMOTE_ADDR")


def _set_refresh_cookie(response, raw):
    response.set_cookie(
        settings.AUTH_REFRESH_COOKIE_NAME,
        raw,
        max_age=int(settings.AUTH_REFRESH_TOKEN_LIFETIME.total_seconds()),
        httponly=True,
        secure=settings.AUTH_COOKIE_SECURE,
        samesite="Strict",
        path=settings.AUTH_REFRESH_COOKIE_PATH,
    )


def _clear_refresh_cookie(response):
    response.delete_cookie(
        settings.AUTH_REFRESH_COOKIE_NAME,
        path=settings.AUTH_REFRESH_COOKIE_PATH,
        samesite="Strict",
    )


class LoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [LoginIPThrottle, LoginUsernameThrottle]

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = authenticate(
            request,
            username=serializer.validated_data["username"],
            password=serializer.validated_data["password"],
        )
        if user is None:
            known = User.objects.filter(
                username=serializer.validated_data["username"]
            ).first()
            audit.record(
                action="auth.login_failed",
                organization=known.organization if known else None,
                obj=known,
                summary=(
                    "Failed login for a known account"
                    if known
                    else "Failed login for an unknown username"
                ),
                # never the typed text
                after={"known_account": known is not None},
            )
            return Response(
                {"detail": "Invalid username or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        user_agent, ip_address = _client_info(request)
        access, refresh = start_session(
            user, user_agent=user_agent, ip_address=ip_address)
        audit.record(action="auth.login", actor=user, obj=user,
                     summary=f"{user.username} signed in")
        response = Response(
            {"access": access, "user": UserSerializer(user).data})
        _set_refresh_cookie(response, refresh)
        return response


class RefreshView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]  # imported below
    throttle_scope = "refresh"

    def post(self, request):
        raw = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE_NAME)
        failure = Response(
            {"detail": "Session expired. Please log in again."},
            status=status.HTTP_401_UNAUTHORIZED,
        )
        if not raw:
            return failure
        user_agent, ip_address = _client_info(request)
        try:
            access, new_refresh = rotate_refresh_token(
                raw, user_agent=user_agent, ip_address=ip_address
            )
        except TokenError:
            _clear_refresh_cookie(failure)
            return failure
        response = Response({"access": access})
        _set_refresh_cookie(response, new_refresh)
        return response


class LogoutView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        raw = request.COOKIES.get(settings.AUTH_REFRESH_COOKIE_NAME)
        if raw:
            revoke_refresh_token(raw)
        response = Response(status=status.HTTP_204_NO_CONTENT)
        _clear_refresh_cookie(response)
        return response


class MeView(APIView):
    def get(self, request):
        assignments = request.user.role_assignments.filter(
            revoked_at__isnull=True
        ).select_related("role", "branch")
        return Response(
            {
                "user": UserSerializer(request.user).data,
                "assignments": [
                    {
                        "role": a.role.name,
                        "branch": a.branch.public_id if a.branch_id else None,
                        "branch_name": a.branch.name if a.branch_id else None,
                    }
                    for a in assignments
                ],
            }
        )
