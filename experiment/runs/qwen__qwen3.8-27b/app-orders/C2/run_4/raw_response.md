I'll start by exploring the project structure to understand what's already there.

<tool_call>
<function=list_files>
<parameter=path>
.
</parameter>
</function>
</tool_call>
<tool_call>
<function=read_file>
<parameter=path>
README.md
</parameter>
<parameter=offset>
1
</parameter>
<parameter=limit>
100
</parameter>
</function>
</tool_call>