// Senha do site no Cloudflare Pages.
// Roda antes de cada pedido: sem o cookie certo, mostra a tela de senha.
// A senha fica na variável SENHA, que você escolhe no painel do Cloudflare
// (Workers & Pages > imdb-em-alta > Settings > Variables and Secrets).
// Trocar a senha lá derruba o acesso de todo mundo que já tinha entrado.

const COOKIE = 'imdb_em_alta';
const UM_ANO = 365 * 24 * 60 * 60;

async function sha256(texto) {
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(texto));
  return [...new Uint8Array(bytes)].map(b => b.toString(16).padStart(2, '0')).join('');
}

// compara sem revelar, pelo tempo de resposta, quantas letras bateram
async function iguais(a, b) {
  const [x, y] = await Promise.all([sha256(String(a)), sha256(String(b))]);
  let dif = 0;
  for (let i = 0; i < x.length; i++) dif |= x.charCodeAt(i) ^ y.charCodeAt(i);
  return dif === 0;
}

function lerCookie(pedido, nome) {
  const todos = pedido.headers.get('Cookie') || '';
  for (const parte of todos.split(';')) {
    const i = parte.indexOf('=');
    if (i > 0 && parte.slice(0, i).trim() === nome) return parte.slice(i + 1).trim();
  }
  return '';
}

// só aceita voltar para uma página deste mesmo site
function destinoSeguro(volta) {
  const v = String(volta || '/');
  if (!v.startsWith('/') || v.startsWith('//') || v.includes('\\')) return '/';
  return v;
}

function escapar(t) {
  return String(t).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function telaDeSenha(volta, erro, status) {
  const html = `<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>IMDb em alta</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 24px;
    background: #0d0d0d; color: #f2f2f2;
    font: 16px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  }
  form { width: 100%; max-width: 340px; display: grid; gap: 14px; }
  h1 { margin: 0; font-size: 28px; }
  p { margin: 0; color: #a6a6a6; font-size: 14px; }
  input {
    width: 100%; padding: 12px 14px; font: inherit; color: inherit;
    background: #1a1a1a; border: 1px solid #333; border-radius: 10px;
  }
  input:focus { outline: 2px solid #4a90e2; outline-offset: 1px; border-color: transparent; }
  button {
    padding: 12px 14px; font: inherit; font-weight: 600; color: #0d0d0d;
    background: #f2f2f2; border: 0; border-radius: 10px; cursor: pointer;
  }
  .erro { color: #ff8a80; }
</style>
</head>
<body>
<form method="post" action="/entrar">
  <h1>IMDb em alta</h1>
  <p>Site particular. Digite a senha para entrar; neste aparelho ela fica lembrada por um ano.</p>
  <input type="password" name="senha" autocomplete="current-password" placeholder="Senha" aria-label="Senha" required autofocus>
  <input type="hidden" name="volta" value="${escapar(volta)}">
  ${erro ? '<p class="erro" role="alert">Senha errada. Tente de novo.</p>' : ''}
  <button type="submit">Entrar</button>
</form>
</body>
</html>`;
  return new Response(html, {
    status,
    headers: {
      'Content-Type': 'text/html; charset=utf-8',
      'Cache-Control': 'no-store',
      'X-Robots-Tag': 'noindex, nofollow',
    },
  });
}

export async function onRequest({ request, env, next }) {
  const senha = env.SENHA;
  if (!senha) {
    return new Response('Falta escolher a senha: crie a variável SENHA nas configurações do projeto no Cloudflare.', {
      status: 503,
      headers: { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' },
    });
  }
  const url = new URL(request.url);
  const chave = await sha256('imdb-em-alta:' + senha); // muda quando a senha muda

  if (url.pathname === '/entrar' && request.method === 'POST') {
    let digitada = '', volta = '/';
    try {
      const form = await request.formData();
      digitada = form.get('senha') || '';
      volta = destinoSeguro(form.get('volta'));
    } catch (e) { /* formulário inválido: trata como senha errada */ }
    if (digitada && await iguais(digitada, senha)) {
      return new Response(null, {
        status: 303,
        headers: {
          Location: volta,
          'Set-Cookie': `${COOKIE}=${chave}; Max-Age=${UM_ANO}; Path=/; HttpOnly; Secure; SameSite=Lax`,
          'Cache-Control': 'no-store',
        },
      });
    }
    await new Promise(r => setTimeout(r, 1000)); // atrasa quem tenta adivinhar
    return telaDeSenha(volta, true, 401);
  }

  if (url.pathname === '/sair') {
    return new Response(null, {
      status: 303,
      headers: { Location: '/', 'Set-Cookie': `${COOKIE}=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Lax`, 'Cache-Control': 'no-store' },
    });
  }

  if (await iguais(lerCookie(request, COOKIE), chave)) {
    const resposta = await next();
    const nova = new Response(resposta.body, resposta);
    nova.headers.set('X-Robots-Tag', 'noindex, nofollow');
    nova.headers.set('Cache-Control', 'private, no-cache');
    return nova;
  }

  return telaDeSenha(url.pathname + url.search, false, 401);
}
