import {
  canFollowCrossing,
  FOLLOW_LIMIT_MESSAGE,
} from '../follow-limit';

describe('A6: follow limit', () => {
  const following = Array.from(
    { length: 20 },
    (_, index) => `crossing-${index}`,
  );

  it('allows following a 20th crossing', () => {
    expect(
      canFollowCrossing(following.slice(0, 19), 'crossing-20'),
    ).toBe(true);
  });

  it('rejects following a 21st crossing', () => {
    expect(
      canFollowCrossing(following, 'crossing-21'),
    ).toBe(false);
  });

  it('allows an already followed crossing', () => {
    expect(
      canFollowCrossing(following, 'crossing-0'),
    ).toBe(true);
  });

  it('provides a clear limit message', () => {
    expect(FOLLOW_LIMIT_MESSAGE).toContain('20 crossings');
    expect(FOLLOW_LIMIT_MESSAGE).toContain('Unfollow');
  });
});