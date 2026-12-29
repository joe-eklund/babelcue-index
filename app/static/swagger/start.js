// Swagger UI (Apache-2.0) with our own settings. Everything it needs is served from here.
{
  const root = document.documentElement
  const scheme = matchMedia('(prefers-color-scheme: dark)')
  const follow = () => root.classList.toggle('dark-mode', root.dataset.theme ? root.dataset.theme === 'dark' : scheme.matches)
  follow()
  scheme.addEventListener('change', follow)
  new MutationObserver(follow).observe(root, { attributeFilter: ['data-theme'] })

  SwaggerUIBundle({
    url: '/api/v1/openapi.json',
    domNode: document.getElementById('try'),
    tryItOutEnabled: true,
    supportedSubmitMethods: ['get'],
    validatorUrl: null, // it would ask another website
    defaultModelsExpandDepth: -1,
    syntaxHighlight: false, // the whole list is too long for it
  })
}
