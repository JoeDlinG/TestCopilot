import { useEffect } from 'react'

/**
 * Keep the backend aware of the UI window, so it can shut itself down when the
 * window goes away (`backend/app/core/session_guard.py`).
 *
 * Why a heartbeat and not just `beforeunload`: a reload fires the very same
 * event as a close, and Chromium throttles timers of a hidden page to ~1/min,
 * so "no ping" alone cannot tell "closed" from "minimised". The handshake
 * therefore reports both signals and lets the server decide:
 *
 *  - `ui-attach`    — a page loaded (new session id per load).
 *  - `ui-heartbeat` — proof of life + whether the page is visible.
 *  - `ui-detach`    — `pagehide` (fires on close, reload and bfcache).
 *
 * F5 must never kill the server: the old page detaches, the new one attaches
 * within the server's grace window. Everything here is best effort — a failure
 * must never break the UI.
 */
export function useUiSession(): void {
  useEffect(() => {
    const sid = `ui-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
    let stopped = false

    const post = (path: string, body: Record<string, unknown>) => {
      fetch(`/api/system/${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sid, ...body }),
        keepalive: true,
      }).catch(() => { /* the guard is advisory only */ })
    }

    const beat = () => {
      if (!stopped) post('ui-heartbeat', { hidden: document.visibilityState !== 'visible' })
    }

    const isHidden = () => document.visibilityState !== 'visible'

    post('ui-attach', { hidden: isHidden() })
    // 4 s: small enough that a close is noticed quickly, large enough that a
    // long-running page never floods the log.
    const timer = window.setInterval(beat, 4000)

    const onVisibility = () => beat()

    const onPageHide = (e: PageTransitionEvent) => {
      // A page entering the back/forward cache will come back; detaching it
      // would make the guard exit while the user is one "back" away.
      if (e.persisted) return
      stopped = true
      const blob = new Blob([JSON.stringify({ sid })], { type: 'application/json' })
      // sendBeacon is the only request the browser reliably delivers while a
      // document is being torn down; fetch(keepalive) is the fallback.
      if (navigator.sendBeacon) {
        navigator.sendBeacon('/api/system/ui-detach', blob)
      } else {
        post('ui-detach', {})
      }
    }

    // Restored from the bfcache: the server ignores beats from unknown
    // sessions, so the page has to re-attach explicitly.
    const onPageShow = (e: PageTransitionEvent) => {
      if (!e.persisted) return
      stopped = false
      post('ui-attach', { hidden: isHidden() })
    }

    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('pagehide', onPageHide)
    window.addEventListener('pageshow', onPageShow)

    return () => {
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibility)
      window.removeEventListener('pagehide', onPageHide)
      window.removeEventListener('pageshow', onPageShow)
      // Deliberately no detach here: an unmount is a route change, not a
      // closed window.
    }
  }, [])
}
