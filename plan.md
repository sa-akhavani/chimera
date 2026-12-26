I am defining project chimera for http request generation for testing different web frameworks and servers to see how they deal with different implementation of rfcs. this is going to be an ultimate test generator for web apps and for research

1. rfc brain agent. reads all rfc for different content types and http/1.1 headers and generates grammar for our fuzzer
2. upgraded t-reqs http fuzzer guided by the rfc brain
3. a bunch of web frameworks and parsers that the requests would be passed to
4. oracle that evaluates a parsed request and sees which ones were parsed by the frameworks, gives feedback to the brain agent, and brain agent can generate more grammar based on those
5. http method interchangability. it tries to interchange request types

let's design the project structure and boilerplates

i already have a few echo servers setup but i want to expand them to more frameworks and parsers. total 15 or 20

this is t-reqs, but i would like to upgrade it if possible so for each mutation, if we find something from a mutation, we stop mutating on top of that to avoid duplicates structure and boilerplates

the frameworks should all use the framework's default parsers or that language's top parsers to parse the request body
if the framework is able to parse the first field and value from the fuzzer, that is a successful case for our oracle.
