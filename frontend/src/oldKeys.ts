// The app was called DataKiln: what a browser saved under that name (open files, SQL text, pane sizes, the picked
// environment, hidden tips) moves to the new name once. Imported first, before anything reads localStorage.
try {
  for (const old of Object.keys(localStorage).filter((k) => /^datakiln[.:]/.test(k))) {
    const key = old.replace('datakiln', 'eltmo')
    if (localStorage.getItem(key) === null) localStorage.setItem(key, localStorage.getItem(old) ?? '')
    localStorage.removeItem(old)
  }
} catch { /* storage is blocked or full: the page starts with its defaults */ }

export {}
