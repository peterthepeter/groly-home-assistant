# Groly for Home Assistant

Bring your [Groly](https://github.com/peterthepeter/groly) shopping lists into Home Assistant. Add milk from a kitchen dashboard, then check it off in Groly at the store. Both apps show the same list. You can also add items by voice with Alexa.

**New to Groly?** [Set up the Groly app and server](https://github.com/peterthepeter/groly#readme) first. This repository provides the Home Assistant integration.

[Start in Groly](#1-start-in-groly) · [Install](#2-install-via-hacs) · [Connect](#3-connect-your-lists) · [Alexa](#4-add-alexa-voice-control-optional) · [Updates](#updates-and-versions) · [Get help](#if-something-is-missing)

You need Home Assistant **2026.11 or newer**, administrator access and [HACS](https://www.hacs.xyz/docs/use/) set up. Home Assistant must be able to reach your Groly server.

## 1. Start in Groly

1. Open **Settings → Integrations → Home Assistant** in Groly. If this option is missing, update Groly to a version that supports Home Assistant.
2. Select the shopping lists you want to share and tap **Next**. You can only share lists you own.
3. Keep Groly open. You’ll need the server address and key shown here after Home Assistant restarts.

## 2. Install via HACS

1. In Groly, tap **Install via HACS**. If My Home Assistant asks for an address, enter your **Home Assistant** address.
2. Open the link, confirm adding the repository if prompted and select **Download** for Groly in HACS. Choose the latest stable release.
3. Restart Home Assistant.

**If the link doesn’t open HACS**, open **HACS → ⋮ → Custom repositories** in Home Assistant. Paste the following address, choose **Integration** and select **Add**. Then find **Groly** in HACS, download it and restart Home Assistant.

```text
https://github.com/peterthepeter/groly-home-assistant
```

## 3. Connect your lists

1. In Home Assistant, open **Settings → Devices & services → Add integration** and search for **Groly**.
2. Copy the **Groly server address** and **key** from Groly into their separate fields and confirm.
3. Return to Groly. When the connection is confirmed, tap **Done**.

Open **To-do lists** in the Home Assistant sidebar. Each shared list appears automatically. Add an item in Home Assistant and check that it appears in Groly.

**Want a dashboard list?** Edit your dashboard, add a **To-do list** card and choose a Groly list.

## 4. Add Alexa voice control (optional)

1. Set up [Alexa Devices](https://www.home-assistant.io/integrations/alexa_devices/) in Home Assistant with your Amazon account.
2. Go to **Settings → Devices & services → Groly**. Select the gear, then **Pair with Alexa**.
3. Choose one Groly list and one Alexa list. Review the open items in both apps before confirming the merge.

| What you say | Which lists to pair |
| --- | --- |
| “Alexa, add eggs to my shopping list.” | Your main Groly list with Amazon’s default **Shopping List** |
| “Alexa, add charcoal to my Picnic list.” | Your Groly **Picnic** list with a list named **Picnic** in the Alexa app |

Alexa uses its default shopping list for ordinary shopping requests. For another list, create it in the Alexa app and say its name. If the new list is missing in Home Assistant, open **Alexa Devices** and choose **⋮ → Reload** next to your account.

### What happens when I check something off?

Groly and Alexa Devices notify Home Assistant when a list changes. The integration checks the affected pair and confirms the connection with Groly every 10 minutes. Groly warns you after 25 minutes without confirmation. It checks all pairs at startup, after reconnecting and once an hour. If Amazon misses a notification, a change may take up to an hour to appear while both services are online.

**Automatic deletion is on by default for new pairs.** Once Groly and Alexa both show a linked item as completed, the integration permanently deletes the Amazon copy. The item stays checked in Groly and its Home Assistant list. Reopen it in Groly to send it back to Alexa.

To change this, open **Settings → Devices & services → Groly → ⚙ → Automatic deletion on Amazon**. Check the lists where you want deletion enabled, uncheck the others and select **OK**. You can see the setting for each pair under **Diagnostics** on the Groly device.

Alexa Devices returns up to 100 items, including completed ones. Sync pauses at 100. During pairing, you can separately choose to delete the completed Amazon items shown in the count. This takes effect immediately, even if you cancel pairing afterwards.

## Updates and versions

Open **Settings → Devices & services → Groly** to see the integration version. The [Groly server](https://github.com/peterthepeter/groly) has its own version and updates separately.

1. Check that HACS lists Groly as downloaded.
2. HACS checks tracked repositories for updates automatically. Look under **Settings → Updates** in Home Assistant. You can also check [GitHub Releases](https://github.com/peterthepeter/groly-home-assistant/releases) for changes.
3. Back up Home Assistant, install the update and restart Home Assistant. Check the version and your paired lists. Keep your existing Groly connection.

If no update appears, check the [HACS update entity](https://www.hacs.xyz/docs/use/entities/update/) for Groly.

## If something is missing

- **No Groly lists?** Check which lists you shared in Groly. Then open the gear in Home Assistant and select **Connection and retest**.
- **An item disappeared from Alexa?** Check the Alexa app first. Groly keeps the item and waits for it to reappear. Only use **Restore an empty Alexa list** after verifying the list is really empty.
- **Need help?** [Open an issue](https://github.com/peterthepeter/groly-home-assistant/issues). Include your Groly and Home Assistant versions. Keep your key and account details private.

Use HTTPS whenever possible. Local HTTP sends the key and list contents in plain text. Anyone who can edit a shared list in Home Assistant can also change it in Groly.

[HACS guide](https://www.hacs.xyz/docs/faq/custom_repositories/) · [AGPL-3.0 license](LICENSE)
