(() => {
  window.sonarpushConfirm = (message, { requiredText = null } = {}) => new Promise(resolve => {
    const dialog = document.querySelector('#confirm-dialog');
    if (!dialog || typeof dialog.showModal !== 'function') {
      resolve(requiredText ? window.prompt(`${message}\nDigita ${requiredText} per confermare.`) === requiredText : window.confirm(message));
      return;
    }
    const field = dialog.querySelector('#confirm-dialog-field');
    const input = dialog.querySelector('#confirm-dialog-input');
    const button = dialog.querySelector('[value="confirm"]');
    dialog.querySelector('#confirm-dialog-message').textContent = message;
    dialog.querySelector('#confirm-dialog-label').textContent = requiredText ? `Scrivi ${requiredText} per confermare` : '';
    field.hidden = !requiredText;
    input.value = '';
    const update = () => {
      const disabled = !!requiredText && input.value !== requiredText;
      button.disabled = disabled;
      button.classList.toggle('disabled', disabled);
    };
    update();
    input.addEventListener('input', update);
    dialog.returnValue = 'cancel';
    const finish = () => {
      const accepted = dialog.returnValue === 'confirm' && (!requiredText || input.value === requiredText);
      dialog.removeEventListener('close', finish);
      input.removeEventListener('input', update);
      field.hidden = true;
      input.value = '';
      button.disabled = false;
      button.classList.remove('disabled');
      resolve(accepted);
    };
    dialog.addEventListener('close', finish);
    dialog.showModal();
    if (requiredText) input.focus();
  });
})();
