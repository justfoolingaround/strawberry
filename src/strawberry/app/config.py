from pydantic import BaseModel


class UserConfiguration(BaseModel):
    token: str


class VoiceConfiguration(BaseModel):
    channel_id: str
    guild_id: str | None = None
    preferred_region: str | None = None


class Configuration(BaseModel):
    user: UserConfiguration
    voice: VoiceConfiguration
