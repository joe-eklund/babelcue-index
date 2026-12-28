// Signing in and adding a passkey. The only script on this site.
const form = document.querySelector('form[data-passkey]')
const problem = document.querySelector('.problem')
const setup = form.dataset.passkey === 'setup'
const token = location.hash.slice(1)

async function post(path, body) {
  const reply = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  const data = await reply.json()
  if (!reply.ok) throw new Error(data.detail)
  return data
}

form.addEventListener('submit', async (event) => {
  event.preventDefault()
  problem.textContent = ''
  const button = form.querySelector('button')
  button.disabled = true
  try {
    let done
    if (setup) {
      const options = PublicKeyCredential.parseCreationOptionsFromJSON(await post('/admin/setup/options', { token }))
      const credential = await navigator.credentials.create({ publicKey: options })
      done = await post('/admin/setup', { token, name: form.elements.name.value, credential: credential.toJSON() })
    } else {
      const options = PublicKeyCredential.parseRequestOptionsFromJSON(await post('/admin/sign-in/options', {}))
      const credential = await navigator.credentials.get({ publicKey: options })
      done = await post('/admin/sign-in', { credential: credential.toJSON() })
    }
    location.replace(done.to)
  } catch (error) {
    problem.textContent = error.name === 'NotAllowedError' ? 'That was canceled or took too long. Please try again.' : error.message
    button.disabled = false
  }
})
