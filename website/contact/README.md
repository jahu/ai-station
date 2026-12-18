# Business inquiries

The production business page posts only to its own `/api/business` Worker.
The Worker sends a plain-text message through Cloudflare Email Sending to
one verified inbox. It uses the visitor's address for replies. Email Routing
for `business@localune.dev` forwards ordinary mail to the same inbox. No
visitor address is a delivery target. Never enable automatic replies.

## Deployment

The Pages build does not publish this directory. Deploy the Worker separately
when it changes, before publishing a page that depends on a new API contract.

1. In Cloudflare, verify the inbox, enable Email Routing for the main domain,
   and point the business alias at the verified destination. Enable Email
   Sending for `forms.localune.dev` and check its MX, DKIM, SPF and DMARC.
2. Create a managed Turnstile widget for the apex and www hosts. Keep both
   the widget secret and the private inbox out of source control and Pages.
3. In a private temporary directory **outside the checkout**, copy
   `worker.mjs` and `wrangler.json`. Set `send_email[0].destination_address`
   in that copy to the verified inbox and `vars.TURNSTILE_SITEKEY` to the
   widget's public site key. Create a private JSON secrets file with
   `BUSINESS_INBOX` set to the same inbox and `TURNSTILE_SECRET` to the secret.
4. In the temporary directory, run `wrangler deploy --dry-run --secrets-file private.json`,
   inspect the two routes and restricted binding, then deploy without
   `--dry-run`. Do not publish the Wrangler output. Remove the temporary
   directory and sign out of temporary sessions.
5. Check GET on both production endpoints. A POST without a valid verification
   token must fail. Confirm the provider accepts a real test for the verified
   recipient before announcing availability. Check the activity log for delivery.

Use `node --test website/contact/worker.test.mjs` for offline Worker tests.
The browser checks in `website/check_media.py` stub the production endpoint
and challenge. They never submit email. Static previews retain local drafts,
copying, the public mail link and LinkedIn.

Cloudflare documents [verified recipients on the free plan](https://developers.cloudflare.com/email-service/get-started/send-emails/),
[restricted bindings](https://developers.cloudflare.com/email-service/configuration/send-bindings/)
and [server-side Turnstile validation](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/).
