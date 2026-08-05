"use client";

import { useEffect, useState } from "react";

/** `value`, but only after it has stopped changing for `delay` ms.
 *
 * Search boxes here feed a react-query key directly, so an eight-character name used
 * to be eight requests -- eight regex scans server-side, and a result list that
 * flickered through the prefixes on the way to the answer. One request now.
 *
 * ponytail: not useDeferredValue. That defers *rendering*, which is not the cost --
 * the network round trip is, and a deferred render still fires it.
 */
export function useDebounced<T>(value: T, delay = 300): T {
  const [settled, setSettled] = useState(value);

  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), delay);
    return () => clearTimeout(timer);
  }, [value, delay]);

  return settled;
}
