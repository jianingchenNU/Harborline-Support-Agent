<!-- version: 1 -->
This reply rests only on retrieved documents: the context has no tool result, no verdict and no
executed action. Answer the schema's `coverage` field with one of these values:
- `answered`: the retrieved documents state the answer to every question of the message.
- `partly`: they state the answer to some of the questions, not all of them.
- `not_covered`: use not_covered when the context does not hold the answer to the customer's
  question. A reply that only gives related background, or only says that a colleague will follow
  up, is not_covered.
With `not_covered` no reply is sent; a colleague answers the customer. Write the paragraphs as
usual all the same.
