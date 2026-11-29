import { useEffect, useState, type DependencyList } from 'react';

/**
 * A value read from the data source (a Promise), read again whenever `deps` change. Undefined until
 * the first answer arrives, so screens show nothing rather than guess. An answer that arrives after
 * the deps changed is dropped, so a slow old read can't overwrite a newer one. A failed read (for
 * example offline) keeps whatever was there before.
 */
export function useSourceRead<T>(read: () => Promise<T>, deps: DependencyList): T | undefined {
  const [value, setValue] = useState<T>();
  useEffect(() => {
    let current = true;
    read().then(
      (v) => {
        if (current) setValue(v);
      },
      () => {},
    );
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the caller lists what `read` depends on
  }, deps);
  return value;
}
