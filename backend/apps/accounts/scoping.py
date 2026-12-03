from .authz import branches_for


def scoped(queryset, user, codename, branch_field="branch"):
    """Limit a branch-owned queryset to the branches where `user` holds `codename`.

    Every list endpoint for branch data starts here, so a forgotten filter can't leak.
    """
    return queryset.filter(**{f"{branch_field}__in": branches_for(user, codename)})
