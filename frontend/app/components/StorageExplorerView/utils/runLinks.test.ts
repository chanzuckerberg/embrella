import { formatRunLink } from './runLinks';

describe('formatRunLink', () => {
  it.each([
    ['uses', 'uses aretomo3/run001'],
    ['produces', 'produces aretomo3/run001'],
    ['used_by', 'used by aretomo3/run001'],
    ['produced_by', 'produced by aretomo3/run001'],
  ] as const)('reads %s as a phrase', (direction, phrase) => {
    expect(formatRunLink({ direction, software: 'aretomo3', runName: 'run001' })).toBe(phrase);
  });
});
