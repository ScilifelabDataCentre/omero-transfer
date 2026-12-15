"""What to check after unpack, copied from scripts/transfer.sh (L35-42).

README.md and docs/reference.md say the same with other words; which one
is authoritative is an open question for Gökhan. Change it here only.
"""

HEADING = "Verify the transfer in OMERO.web on {server}:"
CHECKLIST = [
    "Project/Dataset tree, image count and thumbnails match the source.",
    "Spot-check tags, key-value pairs, file attachments, ratings and ROIs "
    "on a few images.",
]
NOT_COPIED = (
    "Not transferred: Mask ROIs, rendering settings, and annotations other than "
    "MapAnnotations, Tags, FileAnnotations, ratings and CommentAnnotations."
)
