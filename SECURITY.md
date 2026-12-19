# Security

imtype types into whatever window has focus, as the user running it. Its daemon listens on a socket in
`$XDG_RUNTIME_DIR` (or `$IMTYPE_SOCKET`), and only that user should be able to reach it. Security issues are ways for
another user or process to make it type, to read what is typed through it, or to make it type something other than
what was asked (keys the request didn't name, text sent to another window than the focused one).

Please report them privately, through
[GitHub's vulnerability reporting](https://github.com/nikarh/imtype/security/advisories/new), not in a public issue.
