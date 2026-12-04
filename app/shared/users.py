"""User classes. OOP: one base class, subclasses override what each role may do.

The rest of the app never checks role names. It asks the object:
    if g.user.can_review(): ...
"""

ROLE_LABELS = {
    "director": "Director",
    "associate_director": "Associate Director",
    "manager": "Manager",
    "senior_associate": "Senior Associate",
    "associate": "Associate",
    "intern": "Intern",
    "admin": "IT Admin",
}


class User:
    """Base class: the safe default is 'not allowed'."""

    def __init__(self, row):
        self.user_id = row["user_id"]
        self.name = row["name"]
        self.email = row["email"]
        self.role = row["role"]
        self.is_active = bool(row["is_active"])

    @property
    def role_label(self):
        return ROLE_LABELS.get(self.role, self.role)

    def can_review(self):        # confirm AI suggestions, re-rank, see team view
        return False

    def can_close(self):         # move a task to Done
        return False

    def sees_all(self):          # see every engagement
        return False

    def can_manage_users(self):
        return False

    def is_admin(self):
        return False


class StaffUser(User):
    """Senior associate, associate, intern: works on own tasks."""


class Manager(User):
    """Manager and associate director: reviews, chases and closes work."""

    def can_review(self):
        return True

    def can_close(self):
        return True


class Director(Manager):
    def sees_all(self):
        return True

    def can_manage_users(self):
        return True


class Admin(User):
    """IT only: manages accounts, cannot read client tasks (least privilege)."""

    def can_manage_users(self):
        return True

    def is_admin(self):
        return True


_ROLE_CLASSES = {
    "director": Director,
    "associate_director": Manager,
    "manager": Manager,
    "senior_associate": StaffUser,
    "associate": StaffUser,
    "intern": StaffUser,
    "admin": Admin,
}


def make_user(row):
    """Pick the right class for this row's role (polymorphism)."""
    return _ROLE_CLASSES.get(row["role"], StaffUser)(row)
