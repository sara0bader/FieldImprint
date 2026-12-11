# Working on LocalVision

- Explain changes in plain language and leave a working experiment the owner can try. The owner is learning through the product and can make better decisions after trying it.
- Make routine, reversible implementation choices. Ask before adding major product directions, removing existing features, spending money, or publishing. The repository and project name need approval before any public release.
- Treat the private reference implementation and unrelated repositories as read-only. Keep proprietary logic, personal files, credentials, private datasets and local machine paths out of this project.
- Preserve the boundary between image input, OCR, interpretation, storage, and the browser. OCR evidence stays traceable to the original photo. A new interpretation must be able to reuse recognition results. The default workflow runs on-device.
- Exercise changes through normal entry points. Report tests on Apple Vision and Tesseract separately, and distinguish OCR errors from extraction errors. Record failures and uncertainty as well as successes.
- Maintain three primary documents. `README.md` is for users, this file describes how to collaborate, and `HANDOFF.md` records research, decisions, results and unresolved work.
