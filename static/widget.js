/* Chat widget. Add to any allowed website:
   <script src="https://YOUR-BOT-ADDRESS/static/widget.js" defer></script> */
(function () {
  if (window.__supportChat) return;
  window.__supportChat = true;
  var bot = new URL('/', document.currentScript.src).href;

  function start() {
    var button = document.createElement('button');
    button.type = 'button';
    button.textContent = 'Chat with us';
    button.setAttribute('aria-expanded', 'false');
    button.style.cssText = 'position:fixed;right:20px;bottom:20px;z-index:2147483647;background:#0F2A5C;color:#fff;border:0;border-radius:99px;padding:14px 20px;font:600 15px system-ui,sans-serif;cursor:pointer;box-shadow:0 6px 18px rgba(0,0,0,.25)';

    var frame = document.createElement('iframe');
    frame.title = 'Support chat';
    frame.style.cssText = 'display:none;position:fixed;right:20px;bottom:84px;z-index:2147483647;width:400px;max-width:calc(100vw - 40px);height:600px;max-height:calc(100vh - 104px);border:1px solid #D6E0EE;border-radius:12px;background:#fff;box-shadow:0 12px 36px rgba(0,0,0,.25)';

    button.onclick = function () {
      var open = frame.style.display === 'none';
      if (open && !frame.src) frame.src = bot;   // load the bot only when first opened
      frame.style.display = open ? 'block' : 'none';
      button.textContent = open ? 'Close chat' : 'Chat with us';
      button.setAttribute('aria-expanded', String(open));
    };
    document.body.append(frame, button);
  }

  if (document.body) start();
  else document.addEventListener('DOMContentLoaded', start);
})();
