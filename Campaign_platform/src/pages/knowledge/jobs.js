import { useCallback, useEffect, useRef, useState } from "react"
import { kbJob, kbJobs } from "./kbApi"

export const POLL_MS = 30000
export const isAskJob = (j) => j?.kind === "ask"

// Recent requests (Ask or Draft), refreshed every 30 s while any is queued.
export function useJobList(filter) {
  const [jobs, setJobs] = useState([])
  const [error, setError] = useState("")
  const filterRef = useRef(filter)
  filterRef.current = filter

  const refresh = useCallback(async () => {
    try {
      const data = await kbJobs(20)
      setJobs((data.jobs || []).filter((j) => filterRef.current(j)))
      setError("")
    } catch (e) {
      setError(e.message)
    }
  }, [])

  useEffect(() => { refresh() }, [refresh])

  const anyQueued = jobs.some((j) => j.status === "queued")
  useEffect(() => {
    if (!anyQueued) return undefined
    const t = setInterval(refresh, POLL_MS)
    return () => clearInterval(t)
  }, [anyQueued, refresh])

  return { jobs, error, refresh }
}

// The job on screen; polled every 30 s until it is done or failed.
export function useActiveJob(onSettled) {
  const [job, setJob] = useState(null)
  const settledRef = useRef(onSettled)
  settledRef.current = onSettled

  const jobId = job?.job_id
  const queued = job?.status === "queued"
  useEffect(() => {
    if (!jobId || !queued) return undefined
    let live = true
    const tick = async () => {
      try {
        const fresh = await kbJob(jobId)
        if (!live) return
        setJob((cur) => (cur?.job_id === jobId ? { ...cur, ...fresh, citations: fresh.citations?.length ? fresh.citations : cur.citations } : cur))
        if (fresh.status !== "queued") settledRef.current?.()
      } catch {
        // keep polling; a transient error should not drop the request
      }
    }
    const t = setInterval(tick, POLL_MS)
    return () => { live = false; clearInterval(t) }
  }, [jobId, queued])

  // Open a job from the list: show what we have, then fetch the full record.
  const open = useCallback(async (j) => {
    setJob(j)
    try {
      const fresh = await kbJob(j.job_id)
      setJob((cur) => (cur?.job_id === j.job_id ? { ...cur, ...fresh } : cur))
    } catch {
      // the list entry is enough to show
    }
  }, [])

  return { job, setJob, open }
}
