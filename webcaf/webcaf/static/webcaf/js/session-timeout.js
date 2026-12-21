/*
 * Inactivity warning for signed-in pages.
 *
 * The server decides whether the session is active and how long it has left. This
 * script only reports activity, asks the server for the time left and shows it.
 * Nothing here can keep a session alive that the server has ended.
 */
(function () {
  'use strict'

  var dialog = document.getElementById('session-timeout-warning')
  if (!dialog || !window.fetch || typeof dialog.showModal !== 'function') {
    return
  }

  var config = dialog.dataset
  var warningMs = Number(config.warningSeconds) * 1000
  var renewIntervalMs = Number(config.renewIntervalSeconds) * 1000
  var countdown = dialog.querySelector('[data-countdown]')
  var staySignedIn = dialog.querySelector('[data-stay-signed-in]')
  var announcement = dialog.querySelector('[data-countdown-announcement]')
  // Screen readers hear the time left at these points, not every second.
  var announceAt = [120, 60, 30, 20, 10]

  var deadline = 0
  var warningTimer = null
  var countdownTimer = null
  var retryTimer = null
  var renewTimer = null
  var lastRenewAt = Date.now()
  var renewing = false
  var leaving = false
  var signingOut = false
  var lastAnnounced = null

  // Other tabs are only told to ask the server again. They never trust the message itself.
  var channel = 'BroadcastChannel' in window ? new BroadcastChannel('webcaf-session') : null
  // Browsers fire a longer timer at once, so a long wait is made in steps.
  var longestTimerMs = 2147483647
  // Requests are numbered as they are sent, so an answer that was overtaken can be told apart.
  var requestsSent = 0
  var newestAnswerApplied = 0

  function tellOtherTabs () {
    if (channel) {
      channel.postMessage('changed')
    }
  }

  function describe (seconds) {
    if (seconds > 60) {
      var minutes = Math.ceil(seconds / 60)
      return minutes + ' minutes'
    }
    if (seconds === 60) {
      return '1 minute'
    }
    return seconds + (seconds === 1 ? ' second' : ' seconds')
  }

  function secondsLeft () {
    return Math.max(0, Math.ceil((deadline - Date.now()) / 1000))
  }

  function showCountdown () {
    var seconds = secondsLeft()
    countdown.textContent = describe(seconds)
    countdown.dataset.secondsLeft = String(seconds)
    if (lastAnnounced === null || (announceAt.indexOf(seconds) !== -1 && seconds !== lastAnnounced)) {
      lastAnnounced = seconds
      announcement.textContent = 'For your security, we will sign you out in ' + describe(seconds) + '.'
    }
    if (seconds <= 0) {
      window.clearInterval(countdownTimer)
      countdownTimer = null
      askServer()
    }
  }

  function openWarning () {
    if (!dialog.open) {
      lastAnnounced = null
      dialog.showModal()
    }
    if (!countdownTimer) {
      countdownTimer = window.setInterval(showCountdown, 1000)
    }
    showCountdown()
  }

  function closeWarning () {
    window.clearInterval(countdownTimer)
    countdownTimer = null
    announcement.textContent = ''
    if (dialog.open) {
      dialog.close()
    }
  }

  function leave (reason) {
    if (leaving) {
      return
    }
    leaving = true
    tellOtherTabs()
    // A session that ended before its time was signed out in another tab.
    var endedEarly = reason === 'signed-out' && Date.now() < deadline - 5000
    window.location.assign(endedEarly ? config.signedOutUrl : config.expiredUrl)
  }

  function apply (state) {
    if (!state.active) {
      leave(state.reason)
      return
    }
    deadline = Date.now() + state.remaining_seconds * 1000
    warningMs = state.warning_seconds * 1000
    window.clearTimeout(warningTimer)
    var untilWarning = deadline - warningMs - Date.now()
    if (untilWarning > 0) {
      closeWarning()
      // Ask the server before warning: another tab may have renewed the session.
      warningTimer = window.setTimeout(askServer, Math.min(untilWarning, longestTimerMs))
    } else {
      openWarning()
    }
  }

  function request (url, options) {
    options.credentials = 'same-origin'
    options.cache = 'no-store'
    options.headers = options.headers || {}
    options.headers.Accept = 'application/json'
    var sent = ++requestsSent
    return window.fetch(url, options).then(function (response) {
      if (response.status !== 200 && response.status !== 401) {
        throw new Error('Unexpected response ' + response.status)
      }
      return response.json()
    }).then(function (state) {
      state.sent = sent
      return state
    })
  }

  // A status answer says how things stood when it was asked for. If the answer to a later
  // request has already been applied, such as a renewal that overtook it, it is out of date
  // and would bring the warning back on a renewed session. "Signed out" is always final.
  function applyStatus (state) {
    if (state.active && state.sent < newestAnswerApplied) {
      return
    }
    applyAnswer(state)
  }

  function applyAnswer (state) {
    newestAnswerApplied = Math.max(newestAnswerApplied, state.sent)
    apply(state)
  }

  function askServer () {
    window.clearTimeout(retryTimer)
    request(config.statusUrl, { method: 'GET' }).then(applyStatus).catch(function () {
      // No usable answer: offline, or the session was ended by another tab mid-request.
      // The server still enforces the timeout; ask again.
      retryTimer = window.setTimeout(askServer, 2000)
    })
  }

  function renew () {
    window.clearTimeout(renewTimer)
    renewTimer = null
    if (renewing || leaving || signingOut) {
      return
    }
    renewing = true
    lastRenewAt = Date.now()
    request(config.renewUrl, { method: 'POST', headers: { 'X-CSRFToken': config.csrfToken } })
      .then(function (state) {
        renewing = false
        applyAnswer(state)
        if (state.active) {
          tellOtherTabs()
        }
      })
      .catch(function () {
        renewing = false
        askServer()
      })
  }

  // Clicks, keystrokes, scrolling and form changes in this page are recognised activity.
  function onActivity (event) {
    // Signing out is not a wish to stay signed in, wherever the Sign out button is.
    if (signingOut || (event.target instanceof Element && event.target.closest('[data-sign-out]'))) {
      return
    }
    // While the warning is open only Stay signed in (or Escape) renews, so the keyboard
    // can move between Stay signed in and Sign out without closing the warning.
    if (dialog.open) {
      return
    }
    var wait = lastRenewAt + renewIntervalMs - Date.now()
    if (wait <= 0) {
      renew()
    } else if (!renewTimer) {
      renewTimer = window.setTimeout(renew, wait)
    }
  }

  ['click', 'keydown', 'scroll', 'input', 'change', 'touchstart'].forEach(function (name) {
    document.addEventListener(name, onActivity, { capture: true, passive: true })
  })

  // Once a sign-out is on its way, nothing in this page may renew the session.
  document.addEventListener('submit', function (event) {
    if (event.target instanceof Element && event.target.closest('[data-sign-out]')) {
      signingOut = true
      window.clearTimeout(renewTimer)
      renewTimer = null
    }
  }, true)

  staySignedIn.addEventListener('click', renew)

  // Escape closes a dialog, so it means stay signed in. The warning closes when the server confirms.
  dialog.addEventListener('cancel', function (event) {
    event.preventDefault()
    renew()
  })

  // Timers do not run while a device sleeps or a tab is frozen, so ask again on return.
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) {
      askServer()
    }
  })
  window.addEventListener('pageshow', function (event) {
    if (event.persisted) {
      askServer()
    }
  })
  window.addEventListener('online', askServer)
  if (channel) {
    channel.addEventListener('message', askServer)
  }

  apply({
    active: true,
    remaining_seconds: Number(config.remainingSeconds),
    warning_seconds: Number(config.warningSeconds)
  })
  // Opening this page renewed the session on the server, so other tabs ask again.
  tellOtherTabs()
})()
