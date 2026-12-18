import { StorageRunRow, StorageStatus } from '../types';
import { decisionPrefixes, hiddenRunCount } from './decisionPrefixes';

const ROOT = '(session root)';

function run(software: string, name: string): StorageRunRow {
  const folder = `/base/${software}/26mar02a`;
  return {
    id: `${software}-${name}`,
    run: { id: null, name },
    software,
    procRunId: null,
    links: [],
    directoryCount: 1,
    fileCount: 1,
    totalSizeBytes: 1,
    totalSizeDisplay: '1 B',
    lastModified: null,
    pathPrefix: name === ROOT ? folder : `${folder}/${name}`,
    softwarePathPrefix: folder,
    status: 'unset' as StorageStatus,
    decidedAtPrefix: null,
  };
}

describe('decisionPrefixes', () => {
  it('writes one decision per folder when nothing is hidden', () => {
    const runs = [run('aretomo3', 'run001'), run('aretomo3', 'run002'), run('denoise', 'run001')];

    expect(decisionPrefixes(runs, {})).toEqual(['/base/aretomo3/26mar02a', '/base/denoise/26mar02a']);
  });

  it('writes per shown run in a folder with hidden runs, so others do not inherit', () => {
    const runs = [run('aretomo3', 'run001'), run('denoise', 'run001')];

    expect(decisionPrefixes(runs, { aretomo3: 1 })).toEqual([
      '/base/aretomo3/26mar02a/run001',
      '/base/denoise/26mar02a',
    ]);
  });

  it('skips the session root in a partly hidden folder: its directory is the folder', () => {
    const runs = [run('aretomo3', ROOT), run('aretomo3', 'run001')];

    expect(decisionPrefixes(runs, { aretomo3: 1 })).toEqual(['/base/aretomo3/26mar02a/run001']);
  });

  it('has nowhere to write when only a session root is shown', () => {
    expect(decisionPrefixes([run('aretomo3', ROOT)], { aretomo3: 2 })).toEqual([]);
  });
});

describe('hiddenRunCount', () => {
  it('sums hidden runs under the folders the runs span only', () => {
    const runs = [run('aretomo3', 'run001')];

    expect(hiddenRunCount(runs, { aretomo3: 2, denoise: 5 })).toBe(2);
  });
});
