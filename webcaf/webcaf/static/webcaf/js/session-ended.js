/*
 * Loaded on the sign-out confirmation pages. Tells other WebCAF tabs to ask the server
 * about the session, so they leave signed-in content as soon as it has ended here.
 */
(function () {
  'use strict'

  if ('BroadcastChannel' in window) {
    var channel = new BroadcastChannel('webcaf-session')
    channel.postMessage('changed')
    channel.close()
  }
})()
