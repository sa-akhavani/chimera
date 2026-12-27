Two specifications below answer some of the same questions. One supersedes the
other, and implementations exist against both -- a parser follows whatever was
current when it was written, and then keeps that behaviour for compatibility
long after.

Find the questions where they give **different answers for the same bytes**.

Newer: RFC {newer_rfc} -- {newer_title}
Older: RFC {older_rfc} -- {older_title} ({older_status})

```
{text}
```

## The test

`same_bytes_differ` is the whole point. A difference in wording, in scope, in
registration procedure, or in how a requirement is phrased is not something a
fuzzer can observe. What counts is: one byte sequence, two documents, two
different outcomes -- a different parsed value, or acceptance under one and
rejection under the other.

The canonical example in this corpus is XML charset resolution. RFC 3023 §3.1
gives the Content-Type charset parameter precedence over the XML declaration's
own encoding; RFC 7303 obsoletes 3023 and resolves the same question
differently. A body whose declaration and charset parameter disagree is
therefore decoded as different text by parsers written against each, with no
error on either side. That is a conflict. "7303 reorganised the registrations"
is not.

Return an empty list if the two documents differ only in presentation. That is
a common and useful answer -- most revisions are editorial, and reporting an
editorial change as a conflict sends a campaign after something that does not
exist.
