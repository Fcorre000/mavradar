export const MAX_FOLLOWED_CROSSINGS = 20;

export const FOLLOW_LIMIT_MESSAGE =
  'You can follow up to 20 crossings. Unfollow one before adding another.';

export function canFollowCrossing(
  following: string[],
  crossingId: string,
): boolean {
  return (
    following.includes(crossingId) ||
    following.length < MAX_FOLLOWED_CROSSINGS
  );
}