# Twitch

The `twitch` extension reads Twitch's signed-out web interface (`https://gql.twitch.tv/gql`)
with persisted queries and only a `Client-Id` header. It never sends an integrity token: when
Twitch asks for a browser check the person is told so and the extension carries on with what
does not need one.

## What it offers

| Link or action | Result |
|---|---|
| `twitch.tv/<channel>` | title, game and viewers (live), played through yt-dlp |
| `twitch.tv/<channel>/videos` | past broadcasts, each a `/videos/<id>` link |
| `twitch.tv/<channel>/clips?range=24hr\|7d\|30d\|all` (also `/videos?filter=clips&range=…`) | top clips of the period, default 7d |
| `twitch.tv/directory/category/<slug>` | live channels, by viewers, asked for with the full recommendation context (`operations.Recommendations`: sort, languages, tags, system filters) |
| search | the results page first; after one refusal it is not asked again and the search box's own suggestions answer |
| `TwitchExtension.about / panels / schedule` | bio, followers, links and team; panels under the stream; scheduled streams |

## Operations and where each digest comes from

Names, variable shapes and the one-digest-per-operation convention follow yt-dlp's
`TwitchBaseIE._download_gql` and streamlink's `TwitchAPI._gql_persisted_query`. Where the two
differ, yt-dlp's digest is used.

| Operation | Digest | Source |
|---|---|---|
| `ChannelShell` | `fea4573a7bf2…` | streamlink 8.6.3, plugins/twitch.py |
| `StreamMetadata` | `ad022ca32220…` | yt-dlp 2026.12.18, yt_dlp/extractor/twitch.py |
| `VideoMetadata` | `45111672eea2…` | yt-dlp 2026.12.18, yt_dlp/extractor/twitch.py; streamlink agrees |
| `FilterableVideoTower_Videos` | `67004f7881e6…` | yt-dlp 2026.12.18, yt_dlp/extractor/twitch.py |
| `ClipsCards__User` | `1cd671bfa12c…` | yt-dlp 2026.12.18, yt_dlp/extractor/twitch.py |
| `ClipFeedLandedClip` | `0e17c87f9c98…` | recorded from twitch.tv's own web client; in neither project |
| `DirectoryPage_Game` | `86bcceb4e8b1…` | recorded from twitch.tv's own web client; in neither project |
| `SearchTray_SearchSuggestions` | `1d2cd6ae289d…` | recorded from twitch.tv's own web client; in neither project |
| `SearchResultsPage_SearchResults` | `ee645fed322a…` | recorded from twitch.tv's own web client; in neither project |
| `ChannelRoot_AboutPanel` | `3b9cd4edd28e…` | recorded from twitch.tv's own web client; in neither project |
| `ChannelPanels` | `06d5b518ba3b…` | recorded from twitch.tv's own web client; in neither project |
| `StreamSchedule` | `566e760a2eef…` | recorded from twitch.tv's own web client; in neither project |

A stale digest answers `PersistedQueryNotFound`; the person then reads "Twitch changed its web
interface, so this cannot be read until Strawberry is updated", and the log names the operation.
