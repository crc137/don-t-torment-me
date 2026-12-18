/*
✨ CoonDev • https://dev.coonlink.com/

 ▄█▄    ████▄ ████▄    ▄   ██▄   ▄███▄      ▄
 █▀ ▀▄  █   █ █   █     █  █  █  █▀   ▀      █
 █   ▀  █   █ █   █ ██   █ █   █ ██▄▄   █     █
 █▄  ▄▀ ▀████ ▀████ █ █  █ █  █  █▄   ▄▀ █    █
 ▀███▀              █  █ █ ███▀  ▀███▀    █  █
                    █   ██                 █▐
                                           ▐
*/

const startButton = document.getElementById('start');
const statusLine = document.getElementById('status');
let checkoutId = '';

async function verify(callbackStatus) {
  const response = await fetch('/api/checkout?id=' + encodeURIComponent(checkoutId));
  const result = await response.json().catch(() => ({}));
  if (result.status === 'PAID') {
    statusLine.textContent = 'Payment successful.';
    return;
  }
  statusLine.textContent = `Payment not completed (status: ${result.status || 'unknown'}${callbackStatus && callbackStatus !== result.status ? `, callback: ${callbackStatus}` : ''})`;
}

startButton.addEventListener('click', async () => {
  startButton.disabled = true;
  statusLine.textContent = 'Creating checkout...';
  const response = await fetch('/api/checkout', {method: 'POST',headers: {'Content-Type': 'application/json'},body: JSON.stringify({amount: 1, description: 'Payment test'})});
  const result = await response.json().catch(() => ({}));
  if (!result.id) {
    statusLine.textContent = result.message || 'Failed to create checkout';
    startButton.disabled = false;
    return;
  }
  checkoutId = result.id;
  statusLine.textContent = 'Enter your card details.';
  SumupCard.mount({id: 'sumup-card',checkoutId,onResponse(type, body) {
      const status = body && typeof body === 'object' && 'status' in body ? String(body.status ?? '') : '';
      if (type === 'success') verify(status);
      else statusLine.textContent = `Widget: ${type}${status ? ` (${status})` : ''}`;
    },
  });
});
