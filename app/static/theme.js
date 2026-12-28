// Light or dark: follows the computer's setting until someone presses the button. Loaded before the
// page is drawn, so it never flashes in the other colors.
const root = document.documentElement
const system = matchMedia('(prefers-color-scheme: dark)')
const systemTheme = () => (system.matches ? 'dark' : 'light')

function saved() {
  try { return localStorage.getItem('theme') } catch { return null }
}
if (saved()) root.dataset.theme = saved()

addEventListener('DOMContentLoaded', () => {
  const button = document.getElementById('theme')
  const update = () => {
    const to = (root.dataset.theme ?? systemTheme()) === 'dark' ? 'light' : 'dark'
    button.dataset.to = to
    button.title = `Switch to ${to} mode`
    button.setAttribute('aria-label', button.title)
  }
  button.addEventListener('click', () => {
    const theme = button.dataset.to
    // Back to the computer's own setting: follow it again.
    if (theme === systemTheme()) delete root.dataset.theme
    else root.dataset.theme = theme
    try {
      if (theme === systemTheme()) localStorage.removeItem('theme')
      else localStorage.setItem('theme', theme)
    } catch { /* not remembered then */ }
    update()
  })
  system.addEventListener('change', update)
  update()
  button.hidden = false
})
