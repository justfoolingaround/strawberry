"""Constants of strawberry_remote.ext.pornhub."""

SEARCH_URL = "https://www.pornhub.com/video/search"
"""The page a search is read from: the same one yt-dlp's listing extractor reads."""

VIEW_URL = "https://www.pornhub.com/view_video.php?viewkey={}"
"""A video's page, from its view key."""

AGE_COOKIES = {
    "age_verified": "1",
    "accessAgeDisclaimerPH": "1",
    "accessAgeDisclaimerUK": "1",
    "accessPH": "1",
}
"""What a visitor who confirmed their age sends: the cookies yt-dlp sets."""

REQUEST_SECONDS = 15
"""How long to wait for the search page."""

RESULT_ITEM = "li.pcVideoListItem"
"""One result on a search page."""

THUMBNAIL_ATTRIBUTES = ("data-mediumthumb", "data-image")
"""Where the picture's real address is, by how common: `src` is a placeholder."""
