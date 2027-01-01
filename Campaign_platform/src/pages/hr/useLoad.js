import { useCallback, useEffect, useRef, useState } from "react"

/** Loads data for a page; a slow older answer never replaces a newer one. */
export default function useLoad(fn, deps, every) {
  const [state, set] = useState({ data: null, error: "" })
  const turn = useRef(0)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const load = useCallback(async () => {
    const mine = ++turn.current
    try {
      const data = await fn()
      if (mine === turn.current) set({ data, error: "" })
    } catch (e) {
      if (mine === turn.current) set(s => ({ ...s, error: e.message }))
    }
  }, deps)
  useEffect(() => {
    load()
    const t = every && setInterval(load, every)
    return () => { turn.current++; clearInterval(t) }
  }, [load, every])
  return { ...state, load, setData: data => { turn.current++; set({ data, error: "" }) } }
}
