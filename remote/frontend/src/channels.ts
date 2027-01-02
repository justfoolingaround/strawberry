import type { Channel, Directory } from "./types";

/** The place for "direct messages and group chats" (they have no server). */
export const DIRECT = "@dm";
/** A list this long gets a filter box. */
export const FILTER_FROM = 8;

export const matches = (name: string, query: string) =>
  name.toLowerCase().includes(query.trim().toLowerCase());

/** How many places there are to look in: each server, and the chats as one. */
export function placeCount(d: Directory): number {
  return d.guilds.length + (d.direct.length > 0 ? 1 : 0);
}

/** Where the sheet opens: where you already are; with only one place to look,
 * straight in; otherwise (null) the list of places. */
export function openingPlace(d: Directory, joined: Channel | null): string | null {
  if (joined) return joined.guild_id ?? DIRECT;
  if (placeCount(d) !== 1) return null;
  return d.direct.length > 0 ? DIRECT : (d.guilds[0]?.id ?? null);
}

/** The sheet's heading for where it is. */
export function sheetTitle(where: string | null, guildName: string | undefined, joined: boolean): string {
  if (where === null) return joined ? "Change channel" : "Join a channel";
  return where === DIRECT ? "Direct messages" : (guildName ?? "Server");
}

/** The one letter standing in for a server with no icon. */
export const initialOf = (name: string): string => [...name][0]?.toUpperCase() ?? "?";

/** "3 chats", "1 voice channel". */
export const plural = (n: number, one: string, many = `${one}s`): string => `${n} ${n === 1 ? one : many}`;
