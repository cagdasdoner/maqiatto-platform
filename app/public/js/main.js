
function signupSubmit(token) {
  var email = $('#signup-form #email'),
    password = $('#signup-form #password'),
    confirmPassword = $('#signup-form #confirmPassword');

  if (email.val() !== '' && password.val() !== '' && confirmPassword.val() !== '') {
    $.ajax({
      type: 'POST',
      url: '/signup',
      data: {
        email: email.val(),
        password: password.val(),
        confirmPassword: confirmPassword.val(),
        recaptcha: token,
        _csrf : $('meta[name="csrf-token"]').attr('content')
      },
      dataType: 'json',
      error: function (data) {
        document.location = "signup"
        return false;
      },
      success : function (data, res) {
        if (data.success === true) {
          document.location = "examples"
          return true;
        } else {
          document.location = "signup"
          return false;
        }
      }
    });
  } 
  else {
    document.location = "signup"
    return false;
  }
}

// Close the account menu on a click outside it or on Escape.
document.addEventListener('click', function (e) {
  document.querySelectorAll('details.usermenu[open]').forEach(function (d) {
    if (!d.contains(e.target)) { d.removeAttribute('open'); }
  });
});
document.addEventListener('keydown', function (e) {
  if (e.key === 'Escape') {
    document.querySelectorAll('details.usermenu[open]').forEach(function (d) { d.removeAttribute('open'); });
  }
});
