# Using esync in VS Code

[日本語](guide.md) · [Extension setup](../README.en.md) · [CLI guide](../../README.en.md)

This guide follows the synchronization workflow in esync extension 0.5.0 and CLI 1.5.0. The localized extension follows the VS Code display language, with Japanese for Japanese locales and English otherwise. The original screenshots below use the Japanese UI. The English control names refer to the localized build. All example documents, times and entry IDs come from a local demo server.

The [eight-page Japanese PDF](esync-guide/esync-vscode-guide.pdf) includes screenshots from versions 0.3.0 and 0.4.1 and features added in 0.5.0.

## 1. Open the project and check the destination

![The sidebar shows the weekly review pending push and the shared note pending pull.](esync-guide/esync-guide-01.png)

*Figure 1. The weekly review has local edits. The shared note has changes on the server.*

1. After installing both the CLI and extension, choose **File → Open Folder** in VS Code. Open the folder containing `.elab-sync.yaml`. Open a Markdown file and select the notebook-shaped **esync** icon in the Activity Bar.
2. In **Active Document**, check the filename, target and entry ID. The example links `週次レビュー.md` (weekly review) to resource **#42** in the team notes target.
3. **Project Sync Status** groups files by state. Select a document to open it. Use the circular arrow **Refresh Sync Status** to check the latest state.

If the icon is missing, run **Developer: Reload Window** from the Command Palette. In a remote session, open the folder on the remote host.

## 2. Save, review and push

![The diff compares the last synchronization with the outgoing document.](esync-guide/esync-guide-02.png)

*Figure 2. The previous version is on the left. The proposed update to entry #42 is on the right.*

1. Save your edits. For a document marked **Pending push**, select **Review Outgoing Changes** in **Active Document**. Select a target if several are available. Check the comparison baseline and entry ID.
2. Read the two sides of the diff. In this example a tentative assignment changes to a designated note-taker and a line about sharing materials is added. For a new document or a missing previous body, check the label above the left side. Read **Current Diff Preview** for image, attachment and configuration changes even when the body is unchanged.
3. Select **Push to eLabFTW** in the diff toolbar or sidebar. **New entry** creates an entry. An existing ID updates that entry. An identified rename retains the previous ID. Check the completion notification and the **Up to date** status.

If you edit a document after opening the diff, save and reopen it. A change to the body, referenced files or target settings can invalidate an older preview.

## 3. Pull changes from eLabFTW

**Pending pull** means the local copy can receive an update from the server. In this example a collaborator changed the shared note's start time from 10:00 to 10:30.

![The pull action for shared note number 43.](esync-guide/esync-guide-03.png)

*Figure 3. The shared note #43 is pending pull.*

![A dialog asks for confirmation of the file and entry ID.](esync-guide/esync-guide-04.png)

*Figure 4. The confirmation dialog identifies the file and entry to retrieve.*

![The updated local Markdown shows the new start time.](esync-guide/esync-guide-05.png)

*Figure 5. The saved local text now shows 10:30.*

1. Open the pending document and verify its filename, type and entry ID.
2. Select **Pull from eLabFTW** under **Active Document**. Save outstanding edits and refresh the status if prompted.
3. Confirm the destination and ID, then select **Pull**. Read the resulting text and check for **Up to date**.

## 4. Resolve overlapping edits

When the document shows **Conflict**, select **Merge Both Sides**. If the same line changed differently, choose which text to keep in the editor.

![VS Code highlights the local 10:45 and remote 11:00 start times.](esync-guide/esync-guide-06.png)

*Figure 6. Two edits to the same start time need a decision.*

1. The upper block is the local version, labeled `ローカル` in the screenshot. Choose **Accept Current Change** to retain 10:45.
2. The lower block comes from eLabFTW. Choose **Accept Incoming Change** to retain 11:00. You can also edit the text manually to combine information.
3. Remove all conflict markers, save, then select **Review Changes**. Read the final text before pushing and check for **Up to date**.

**Whole-document overrides.** Before merging a conflict you can choose **Overwrite eLabFTW with Local Content** or **Overwrite Local Content with eLabFTW**. These actions replace the entire opposing copy, so verify the entry ID and which side you want to keep. With **Unresolved conflict markers**, only the remote version is offered as a whole-document override. To keep local edits, resolve the markers first.

## 5. Edit entry details or create a document from a template

![Entry number 42 with the tag and metadata groups expanded.](esync-guide/esync-guide-07.png)

*Figure 7. The sidebar displays entry #42's tags and metadata.*

Select **Open in eLabFTW** to view the displayed ID in a browser. Expand **Tags**, **Related entries** or **Metadata**. Right-click a heading to add an item, or right-click an existing tag or relationship to remove it. A metadata row accepts a single string value. Arrays and objects are read-only. After confirmation, these changes apply directly to the entry.

![The template picker appears after choosing a target.](esync-guide/esync-guide-08.png)

*Figure 8. Choose a template for the selected destination.*

![A newly created meeting note is untracked and has no assigned ID.](esync-guide/esync-guide-09.png)

*Figure 9. A newly created local meeting note shows Untracked and Unassigned.*

Open the Command Palette and run **esync: Create Document from Template**. Select the target, template and title. Edit and save the generated Markdown. Before your first push, check whether the diff will create a new entry or update an existing ID. Follow [Save, review and push](#2-save-review-and-push).

## 6. Read the log and search from a terminal

![The esync output channel lists sync times, operations, document names and IDs.](esync-guide/esync-guide-10.png)

*Figure 10. The log records a pull of shared note #43 followed by a push.*

Run **esync: Show Sync Log**. The **esync** output channel shows the selected project's 20 most recent operations.

In the folder containing your configuration, use the integrated terminal to search for experiments (`experiments`) or resources (`items`). Add `--target NAME` when you have multiple destinations.

```sh
esync search --entity experiments observations
esync search --entity items --scope all --order lastchange --sort desc manual
```

## 7. Search and open an entry beside the editor

1. Select the magnifying glass in **Active Document** or run **esync: Search Entries**. Choose a project or connection if prompted.
2. Enter a term such as `manual` or submit an empty query for recently updated entries. Experiments and resources appear together in groups of 20. Select **Next 20 results** for the next page.

![The search picker displays the title, type, ID and last update date.](esync-guide/esync-guide-11.png)

*Figure 11. Check the entry type and ID even if several results share a title.*

3. Choose a result and select **Open Entry to the Side**. If the browser requests authentication, sign in to eLabFTW there.
4. To open the active document's own destination, choose **Open eLabFTW Entry to the Side**. This action is also available in the project list when the URL and ID are known.

![An unsaved Markdown draft on the left and the demo entry on the right.](esync-guide/esync-guide-12.png)

*Figure 12. The Markdown draft remains open beside the eLabFTW entry.*

Opening another entry reuses the right-hand editor group. If the integrated browser is unavailable, choose **Open in External Browser**.

## 8. Import a search result, sync a batch and review attachments

### Import a search result

Choose **Pull as Markdown** from the results. Choose a destination folder when needed. Confirm the entry and local filename, then select **Pull**. For an existing tracked copy, choose **Open Markdown**.

![A search result can open beside the document or be imported as Markdown.](esync-guide/esync-guide-13.png)

*Figure 13. Choose between viewing an entry and retrieving a local Markdown copy.*

### Synchronize several files

Select **Select Documents to Push or Pull** in **Project Sync Status**. Check the desired documents. Verify the push and pull counts and every destination before choosing **Sync Selected Documents**. Resolve conflicts one at a time. If the batch stops early, inspect the completed operations in the **esync** output channel and refresh the list.

![Two checked documents have opposite sync directions.](esync-guide/esync-guide-14.png)

*Figure 14. The shared note will be pulled and the weekly review will be pushed.*

### Review outgoing attachments

Open the outgoing diff and expand **Images and Attachments to Push**. **Add** and **Replace** list the referenced filenames. For **Missing file**, check the local path. For **Content unverified**, inspect the same-name file on the server.

![An inspection checklist PDF is queued for the weekly review.](esync-guide/esync-guide-15.png)

*Figure 15. The PDF named 点検表.pdf is about to be added to the weekly review.*
