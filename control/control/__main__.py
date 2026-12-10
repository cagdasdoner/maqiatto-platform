"""MaQiaTTo control service.

  python -m control serve                    run the web endpoints + periodic Patreon sync (default)
  python -m control sync                     one full Patreon sync now
  python -m control register-webhook <uri>   create/update the Patreon webhook and store its secret
  python -m control status                   print counts (no personal data)
"""
import logging
import sys

from . import mailer, patreon, service, store, web


def main(argv):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cmd = argv[1] if len(argv) > 1 else "serve"
    store.init_schema()
    patreon.seed_tokens()
    if cmd == "serve":
        service.start_background()
        mailer.start()
        web.serve()
    elif cmd == "mail-test" and len(argv) == 4:
        # python -m control mail-test <kind> <to>: one sample mail, e.g. to success@simulator.amazonses.com
        mailer.send_test(argv[2], argv[3])
        print("sent")
    elif cmd == "sync":
        print("members synced:", service.full_sync())
    elif cmd == "register-webhook" and len(argv) == 3:
        camp, _ = patreon.campaign()
        hook_id, secret = patreon.ensure_webhook(argv[2], camp["id"])
        if not secret:
            raise SystemExit("Patreon returned no webhook secret")
        store.set_setting("webhook_id", hook_id)
        store.set_setting("webhook_secret", secret)
        print(f"webhook {hook_id} -> {argv[2]} (secret stored)")
    elif cmd == "status":
        for r in store.query("SELECT patron_status, COUNT(*) n FROM patrons GROUP BY 1"):
            print(f"patrons {r['patron_status']}: {r['n']}")
        print("pages:", store.query("SELECT COUNT(*) n, SUM(account_email IS NOT NULL) a FROM pages")[0])
        print("webhook:", store.get_setting("webhook_id", "not registered"),
              "| last sync:", store.get_setting("last_sync", "never"))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
