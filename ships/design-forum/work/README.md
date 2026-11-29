# Design forum workspace

This directory is the reviewers' working folder. The commissioner places each packet in a folder of its own under
`packets/`, which git ignores, and names that folder and the source commit in the order:

```
packets/<packet>/
  COMMIT            the full commit id of the source
  brief.md          one page: what is hard, what changed, what to judge, what to propose
  source/           the page code of the views under review, exactly as at COMMIT
  stills/phone/     PNG stills at a phone's width, made on invented sample data
  stills/desktop/   PNG stills at a desk's width, made on invented sample data
```

Never in a packet: server or deployment files, sign-in or second-step screens, credentials, anything that describes a
protection, or any real person's data, record or research. Reviews are written in each seat's own runtime folder, as
its card directs, never here.
