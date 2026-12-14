// Page-open load order for the Amazon ads dashboards.
//
// On first open the summary board and the strategy board load together and the
// weekly chart waits until both have finished (success or error). Every later
// filter change loads immediately; this gate applies to the initial load only.
const BOARD_KEYS = ["summary", "strategy"]
const finished = new Set()
const listeners = new Set()

export function markDashboardBoardFinished(board) {
  if (!BOARD_KEYS.includes(board)) return
  finished.add(board)
  if (finished.size < BOARD_KEYS.length) return
  for (const listener of [...listeners]) listener()
  listeners.clear()
}

export function whenDashboardBoardsReady(listener) {
  if (finished.size >= BOARD_KEYS.length) {
    listener()
    return
  }
  listeners.add(listener)
  return () => listeners.delete(listener)
}
