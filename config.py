"""
Shop configuration.

ROLES ARE NOW MOSTLY MANAGED IN-APP. The `ADMINS` set below is a *seed* —
those users are permanent admins who can promote/demote others using:

    !role add @user designer
    !role remove @user manufacturer
    !role list

Everything in DESIGNERS / MANUFACTURERS below is also treated as a seed:
on the first run, the bot copies these into the database. After that, the
DB is the source of truth and the bot will use a union of seed + DB.

Slack user IDs look like "U01ABCDEF" — open a user's profile, click ⋯,
and "Copy member ID".
"""

PREFIX = "!"

ADMINS = {
    "U02F33BSBRS", #My Slack ID.
}

DESIGNERS = set()
MANUFACTURERS = set()

KNOWN_MATERIALS = {
    "aluminum",
    "aluminum_2x1",
    "aluminum_1x1",
    "steel",
    "polycarbonate",
    "delrin",
    "wood",
}

MATERIAL_LOCATIONS = {
    "aluminum": "Front rack, long stock",
    "aluminum_2x1": "Back shelf",
    "aluminum_1x1": "Back shelf, bin 2",
    "steel": "Rack B",
    "polycarbonate": "Sheet shelf, top",
    "delrin": "Plastics bin",
    "wood": "Lumber rack",
}

DEFAULT_LOCATION = "General stock area — please label!"